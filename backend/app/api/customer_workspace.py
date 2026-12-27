import secrets
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select

from app.api.cache_invalidation import invalidate
from app.api.chat import chat_completions
from app.api.customer_auth import Mutation, User, ip, service
from app.api.customer_providers import audit, encryption
from app.api.dashboard import Filters, detail, distribution, overview, requests, savings, timeseries
from app.api.limits_admin import service as limits_service
from app.core.errors import GatewayError
from app.core.keys import generate_key, hash_key
from app.db.models import APIKey, ProviderConnection, Tenant
from app.repositories.cache_stats import statistics as cache_statistics
from app.repositories.keys import KeyRepository
from app.schemas.admin import KeyCreate, KeyCreated, KeyView, Page
from app.schemas.cache_invalidation import Invalidation
from app.schemas.chat import ChatRequest
from app.schemas.dashboard import (
    CursorPage,
    Dimension,
    Distribution,
    Metric,
    Overview,
    RequestDetail,
    RequestView,
    Savings,
    Timeseries,
)
from app.services.auth import tenant_context
from app.services.byok_gateway import eligible_registry, scoped_gateway
from app.services.byok_policy import WorkspacePolicy
from app.services.cache import CacheService
from app.services.embeddings import SentenceTransformerEmbedder

router = APIRouter(prefix="/customer", tags=["Customer workspace"])


class WorkspaceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed_models: list[str] = Field(max_length=100)
    byok_default_model: str | None = None
    byok_fallback_models: list[str] | None = Field(default=None, max_length=100)
    routing_mode: Literal["off", "on"] = "off"
    routing_policy: Literal["cost", "balanced", "quality"] = "balanced"
    routing_default_tier: Literal["small", "medium", "powerful"] = "powerful"
    cache_mode: Literal["off", "exact", "semantic", "semantic_shadow"] = "exact"
    similarity_threshold: Decimal | None = Field(default=None, ge=0.5, le=1)
    cache_scope: Literal["tenant", "user"] = "tenant"
    freshness_policy: Literal["strict", "standard"] = "standard"
    cache_ttl_seconds: int = Field(default=3600, ge=1)
    cascade_mode: Literal["off", "on"] = "off"
    cascade_max_escalations: int = Field(default=1, ge=0, le=2)
    rpm_limit: int = Field(default=10, ge=1)
    tpm_limit: int = Field(default=10000, ge=1)
    monthly_budget: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=8)
    budget_enforcement: Literal["soft", "hard"] = "soft"
    budget_warn_thresholds: list[Annotated[int, Field(ge=1, le=100)]] = Field(
        default_factory=lambda: [80, 95], max_length=10
    )

    @model_validator(mode="after")
    def validate_model_preferences(self) -> "WorkspaceSettings":
        selected = set(self.allowed_models)
        if self.byok_default_model is not None and self.byok_default_model not in selected:
            raise ValueError("The default model must be enabled")
        if self.byok_fallback_models is not None and not set(self.byok_fallback_models) <= selected:
            raise ValueError("Fallback models must be enabled")
        return self


class ModelView(BaseModel):
    name: str
    tier: str
    input_price_per_1m: Decimal
    output_price_per_1m: Decimal
    context_window: int
    enabled: bool
    supports_tools: bool
    supports_json_mode: bool


class CustomerRequestView(RequestView):
    connection_display_name: str | None = None


class CustomerRequestDetail(RequestDetail):
    connection_display_name: str | None = None


async def connection_names(request: Request, tenant_id: UUID) -> dict[str, str]:
    async with service(request).sessions() as db:
        rows = await db.execute(
            select(ProviderConnection.id, ProviderConnection.display_name).where(
                ProviderConnection.tenant_id == tenant_id
            )
        )
        return {identity.hex: name for identity, name in rows}


def connection_name(row: RequestView, names: dict[str, str]) -> str | None:
    parts = (row.deployment_id or "").split("-")
    if len(parts) == 3 and parts[0] == "byok":
        return names.get(parts[1])
    return None


async def available_models(request: Request, tenant_id: UUID) -> list[ModelView]:
    settings = service(request).settings
    statuses = (
        ["mock_verified"]
        if settings.byok_mock_enabled and settings.app_env != "production"
        else ["verified"]
    )
    async with service(request).sessions() as db:
        tenant = await db.get(Tenant, tenant_id)
        if tenant is None:
            raise GatewayError(404, "Workspace not found.", "workspace_not_found")
        settings = WorkspacePolicy.model_validate(tenant.byok_policy).restrict(settings)
        connections = list(
            await db.scalars(
                select(ProviderConnection).where(
                    ProviderConnection.tenant_id == tenant_id,
                    ProviderConnection.enabled.is_(True),
                    ProviderConnection.platform_disabled.is_(False),
                    ProviderConnection.status.in_(statuses),
                    ProviderConnection.provider.in_(settings.byok_allowed_providers),
                )
            )
        )
    registry, _ = eligible_registry(
        request.app.state.gateway.models, connections, settings.byok_allowed_models
    )
    return [
        ModelView(
            name=model.name,
            tier=model.tier,
            input_price_per_1m=model.input_price_per_1m,
            output_price_per_1m=model.output_price_per_1m,
            context_window=model.context_window,
            enabled=model.name in (tenant.allowed_models or []),
            supports_tools=model.supports_tools,
            supports_json_mode=model.supports_json_mode,
        )
        for model in registry.models
        if model.enabled
    ]


@router.get("/models")
async def models(user: User, request: Request) -> list[ModelView]:
    encryption(request)
    return await available_models(request, user.tenant_id)


@router.get("/cache/status")
async def cache_status(user: User, request: Request) -> dict[str, Any]:
    cache: CacheService = request.app.state.cache
    async with service(request).sessions() as db:
        tenant = await db.get(Tenant, user.tenant_id)
        if tenant is None:
            raise GatewayError(404, "Workspace not found.", "workspace_not_found")
        config = WorkspacePolicy.model_validate(tenant.byok_policy).restrict(cache.settings)
        result = await cache_statistics(db, user.tenant_id, None, None, None, "tenant")
        result["mode"] = tenant.cache_mode
        result["ttl_seconds"] = tenant.cache_ttl_seconds or config.cache_default_ttl_seconds
        result["similarity_threshold"] = max(
            float(tenant.similarity_threshold or 0), config.cache_similarity_threshold, 0.95
        )
    result["embedding_model"] = cache.embedder.model_name
    result["embedding_available"] = (
        isinstance(cache.raw_embedder, SentenceTransformerEmbedder)
        and cache.raw_embedder.model is not None
    )
    result["semantic_serving_enabled"] = config.byok_semantic_serving_enabled
    return result


@router.get("/settings")
async def settings(user: User, request: Request) -> WorkspaceSettings:
    async with service(request).sessions() as db:
        tenant = await db.get(Tenant, user.tenant_id)
        if tenant is None:
            raise GatewayError(404, "Workspace not found.", "workspace_not_found")
        values = {name: getattr(tenant, name) for name in WorkspaceSettings.model_fields}
        values["cache_ttl_seconds"] = tenant.cache_ttl_seconds or 3600
        values["allowed_models"] = tenant.allowed_models or []
        # An operator may have narrowed the enabled model list since the last edit.
        if tenant.byok_default_model not in values["allowed_models"]:
            values["byok_default_model"] = None
        if tenant.byok_fallback_models is not None:
            values["byok_fallback_models"] = [
                model for model in tenant.byok_fallback_models if model in values["allowed_models"]
            ]
        values["rpm_limit"] = tenant.rpm_limit or service(request).settings.byok_max_rpm
        values["tpm_limit"] = tenant.tpm_limit or service(request).settings.byok_max_tpm
        if tenant.routing_mode not in ("off", "on"):
            values["routing_mode"] = "off"
        if tenant.cascade_mode not in ("off", "on"):
            values["cascade_mode"] = "off"
        if tenant.freshness_policy not in ("standard", "strict"):
            values["freshness_policy"] = "standard"
        return WorkspaceSettings.model_validate(values)


@router.put("/settings", dependencies=[Mutation])
async def update_settings(
    data: WorkspaceSettings, user: User, request: Request
) -> WorkspaceSettings:
    config = service(request).settings
    eligible = {model.name for model in await available_models(request, user.tenant_id)}
    if not set(data.allowed_models) <= eligible:
        raise GatewayError(400, "Select available models only.", "invalid_model")
    if (
        data.rpm_limit > config.byok_max_rpm
        or data.tpm_limit > config.byok_max_tpm
        or data.cache_ttl_seconds > config.cache_max_ttl_seconds
    ):
        raise GatewayError(400, "Platform limit exceeded.", "platform_limit")
    async with service(request).sessions.begin() as db:
        tenant = await db.get(Tenant, user.tenant_id, with_for_update=True)
        if tenant is None or tenant.status != "active":
            raise GatewayError(403, "Workspace unavailable.", "workspace_unavailable")
        if "cache_mode" not in data.model_fields_set:
            data = data.model_copy(update={"cache_mode": tenant.cache_mode})
        restricted = WorkspacePolicy.model_validate(tenant.byok_policy).restrict(config)
        if data.similarity_threshold is not None and float(data.similarity_threshold) < max(
            restricted.cache_similarity_threshold, 0.95
        ):
            raise GatewayError(
                400, "Similarity threshold is below the platform minimum.", "platform_limit"
            )
        if (
            data.cache_mode == "semantic"
            and tenant.cache_mode != "semantic"
            and not restricted.byok_semantic_serving_enabled
        ):
            raise GatewayError(
                400,
                "Experimental semantic serving is disabled by the operator.",
                "semantic_disabled",
            )
        if (
            data.cache_mode in ("semantic", "semantic_shadow")
            and data.cache_mode != tenant.cache_mode
            and config.cache_embedder == "fake"
        ):
            raise GatewayError(400, "Local embedding model is unavailable.", "semantic_unavailable")
        if (
            data.rpm_limit > restricted.byok_max_rpm
            or data.tpm_limit > restricted.byok_max_tpm
            or data.cache_ttl_seconds > restricted.cache_max_ttl_seconds
        ):
            raise GatewayError(400, "Workspace policy limit exceeded.", "platform_limit")
        for name, value in data.model_dump().items():
            setattr(tenant, name, value)
        audit(db, user, request, "workspace.settings", tenant.id)
    return data


@router.get("/keys")
async def keys(
    user: User,
    request: Request,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> Page[KeyView]:
    async with service(request).sessions() as db:
        rows, total = await KeyRepository(db).page(user.tenant_id, offset, limit)
        return Page(
            data=[KeyView.model_validate(row) for row in rows],
            total=total,
            offset=offset,
            limit=limit,
        )


@router.post("/keys", dependencies=[Mutation], status_code=201)
async def create_key(data: KeyCreate, user: User, request: Request) -> KeyCreated:
    config = service(request).settings
    prefix, raw = generate_key()
    async with service(request).sessions.begin() as db:
        tenant = await db.get(Tenant, user.tenant_id, with_for_update=True)
        if tenant is None or tenant.status != "active":
            raise GatewayError(403, "Workspace unavailable.", "workspace_unavailable")
        config = WorkspacePolicy.model_validate(tenant.byok_policy).restrict(config)
        count = await db.scalar(
            select(func.count())
            .select_from(APIKey)
            .where(
                APIKey.tenant_id == user.tenant_id,
                APIKey.status == "active",
            )
        )
        if count is None or count >= config.byok_max_api_keys:
            raise GatewayError(409, "API key limit reached.", "key_limit")
        key = await KeyRepository(db).create(
            user.tenant_id,
            data.name,
            prefix,
            hash_key(raw, config.key_hash_secret.get_secret_value()),
            data.expires_at,
        )
        audit(db, user, request, "gateway_key.create", key.id)
        return KeyCreated(**KeyView.model_validate(key).model_dump(), key=raw)


@router.post("/keys/{key_id}/revoke", dependencies=[Mutation])
async def revoke_key(key_id: UUID, user: User, request: Request) -> KeyView:
    async with service(request).sessions.begin() as db:
        key = await db.scalar(
            select(APIKey)
            .where(APIKey.id == key_id, APIKey.tenant_id == user.tenant_id)
            .with_for_update()
        )
        if key is None:
            raise GatewayError(404, "Key not found.", "key_not_found")
        result = await KeyRepository(db).revoke(key_id)
        assert result is not None
        audit(db, user, request, "gateway_key.revoke", key.id)
        return KeyView.model_validate(result)


@router.get("/overview")
async def customer_overview(user: User, request: Request, filters: Filters) -> Overview:
    return await overview(request, filters.model_copy(update={"tenant_id": user.tenant_id}))


@router.get("/budget")
async def customer_budget(user: User, request: Request) -> dict[str, Any]:
    limits = limits_service(request)
    return await limits.snapshot(await limits.tenant(user.tenant_id))


@router.get("/savings")
async def customer_savings(user: User, request: Request, filters: Filters) -> Savings:
    return await savings(request, filters.model_copy(update={"tenant_id": user.tenant_id}))


@router.get("/requests")
async def customer_requests(
    user: User,
    request: Request,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    status: Literal["success", "error", "rate_limited"] | None = None,
    cache_status: str | None = None,
    start: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    end: Annotated[AwareDatetime | None, Query(alias="to")] = None,
) -> CursorPage[CustomerRequestView]:
    page = await requests(
        request,
        limit=limit,
        cursor=cursor,
        tenant_id=user.tenant_id,
        model=model,
        provider=provider,
        status=status,
        cache_status=cache_status,
        start=start,
        end=end,
    )
    names = await connection_names(request, user.tenant_id)
    return CursorPage[CustomerRequestView](
        data=[
            CustomerRequestView(
                **row.model_dump(), connection_display_name=connection_name(row, names)
            )
            for row in page.data
        ],
        next_cursor=page.next_cursor,
        limit=page.limit,
        window=page.window,
    )


@router.get("/requests/{identity}")
async def customer_request(identity: UUID, user: User, request: Request) -> CustomerRequestDetail:
    row = await detail(identity, request, user.tenant_id)
    names = await connection_names(request, user.tenant_id)
    return CustomerRequestDetail(
        **row.model_dump(), connection_display_name=connection_name(row, names)
    )


@router.get("/timeseries")
async def customer_timeseries(
    user: User,
    request: Request,
    filters: Filters,
    metric: Metric = "requests",
    interval: Literal["hour", "day"] = "hour",
) -> Timeseries:
    return await timeseries(
        request, filters.model_copy(update={"tenant_id": user.tenant_id}), metric, interval
    )


@router.get("/distribution")
async def customer_distribution(
    user: User,
    request: Request,
    filters: Filters,
    by: Dimension = "model",
) -> Distribution:
    return await distribution(request, filters.model_copy(update={"tenant_id": user.tenant_id}), by)


class PlaygroundRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: Literal[True]
    chat: ChatRequest


@router.post("/playground", dependencies=[Mutation], response_model=None)
async def playground(data: PlaygroundRequest, user: User, request: Request) -> Response:
    config = service(request).settings
    if not config.byok_playground_enabled:
        raise GatewayError(403, "Playground is disabled.", "playground_disabled")
    async with service(request).sessions.begin() as db:
        tenant = await db.get(Tenant, user.tenant_id, with_for_update=True)
        if tenant is None or tenant.status != "active":
            raise GatewayError(403, "Workspace unavailable.", "workspace_unavailable")
        if (
            not WorkspacePolicy.model_validate(tenant.byok_policy)
            .restrict(config)
            .byok_playground_enabled
        ):
            raise GatewayError(403, "Playground is disabled.", "playground_disabled")
        key = await db.scalar(
            select(APIKey).where(
                APIKey.tenant_id == user.tenant_id,
                APIKey.is_internal.is_(True),
            )
        )
        if key is None:
            # The revoked row is an accounting identity, with no usable secret.
            key = APIKey(
                tenant_id=tenant.id,
                name="Customer playground",
                is_internal=True,
                key_prefix=secrets.token_hex(4),
                key_hash=secrets.token_hex(32),
                status="revoked",
                revoked_at=datetime.now(UTC),
            )
            db.add(key)
            await db.flush()
        context = tenant_context(tenant, key)
    gateway, context = await scoped_gateway(request, context)
    request.state.auth_context = context
    request.state.customer_gateway = gateway
    return await chat_completions(data.chat, request)


@router.post("/cache/invalidate", dependencies=[Mutation])
async def customer_invalidate(data: Invalidation, user: User, request: Request) -> dict[str, Any]:
    if data.scope in ("global", "request"):
        raise GatewayError(400, "Choose tenant, model or tag invalidation.", "invalid_scope")
    await service(request).throttle("cache-invalidations", str(user.user_id), ip(request))
    async with service(request).sessions() as db:
        tenant = await db.get(Tenant, user.tenant_id)
        if tenant is None or not tenant.allow_self_service_invalidation:
            raise GatewayError(403, "Invalidation is disabled.", "invalidation_disabled")
    return await invalidate(request, data, user.tenant_id, "customer", str(user.user_id))
