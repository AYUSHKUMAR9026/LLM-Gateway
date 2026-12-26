import secrets
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from app.api.cache_invalidation import invalidate
from app.api.chat import chat_completions
from app.api.customer_auth import Mutation, User, ip, service
from app.api.customer_providers import audit, encryption
from app.api.dashboard import Filters, detail, distribution, overview, requests, savings, timeseries
from app.core.errors import GatewayError
from app.core.keys import generate_key, hash_key
from app.db.models import APIKey, ProviderConnection, Tenant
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

router = APIRouter(prefix="/customer", tags=["Customer workspace"])


class WorkspaceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allowed_models: list[str] = Field(max_length=100)
    routing_mode: Literal["off", "on"] = "off"
    routing_policy: Literal["cost", "balanced", "quality"] = "balanced"
    routing_default_tier: Literal["small", "medium", "powerful"] = "powerful"
    cache_mode: Literal["off", "exact"] = "off"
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


class ModelView(BaseModel):
    name: str
    tier: str
    input_price_per_1m: Decimal
    output_price_per_1m: Decimal
    context_window: int
    enabled: bool
    supports_tools: bool
    supports_json_mode: bool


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


@router.get("/settings")
async def settings(user: User, request: Request) -> WorkspaceSettings:
    async with service(request).sessions() as db:
        tenant = await db.get(Tenant, user.tenant_id)
        if tenant is None:
            raise GatewayError(404, "Workspace not found.", "workspace_not_found")
        values = {name: getattr(tenant, name) for name in WorkspaceSettings.model_fields}
        values["cache_ttl_seconds"] = tenant.cache_ttl_seconds or 3600
        values["allowed_models"] = tenant.allowed_models or []
        values["rpm_limit"] = tenant.rpm_limit or service(request).settings.byok_max_rpm
        values["tpm_limit"] = tenant.tpm_limit or service(request).settings.byok_max_tpm
        if tenant.cache_mode not in ("off", "exact"):
            values["cache_mode"] = "off"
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
) -> CursorPage[RequestView]:
    return await requests(
        request,
        limit=limit,
        cursor=cursor,
        tenant_id=user.tenant_id,
        model=model,
        provider=provider,
        status=status,
    )


@router.get("/requests/{identity}")
async def customer_request(identity: UUID, user: User, request: Request) -> RequestDetail:
    return await detail(identity, request, user.tenant_id)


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
