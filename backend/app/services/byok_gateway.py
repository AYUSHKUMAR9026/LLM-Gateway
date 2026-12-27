"""Construct request-scoped execution targets from verified tenant connections."""

import asyncio
import hashlib
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import replace
from decimal import Decimal

import httpx
from fastapi import Request
from sqlalchemy import select

from app.core.auth import AuthContext
from app.core.config import Settings
from app.core.errors import GatewayError
from app.db.models import ProviderConnection, Tenant
from app.db.session import SessionFactory
from app.providers.base import LLMProvider, ProviderRequest
from app.providers.errors import ProviderAuthError
from app.providers.gemini import GeminiProvider
from app.providers.groq import GroqProvider
from app.providers.mock import MockProvider
from app.providers.openai import OpenAIProvider
from app.registry.models import Deployment, MockScript, ModelEntry, ModelRegistry
from app.schemas.chat import NormalizedChunk, NormalizedResponse
from app.services.auth import active_customer_owner
from app.services.balancing import BalancedSelector
from app.services.byok_policy import WorkspacePolicy
from app.services.credential_encryption import CredentialEncryption
from app.services.executor import Executor
from app.services.gateway import Gateway
from app.services.redis_runtime import RedisRuntime

CONCURRENCY_RESERVE = """
local clock = redis.call('TIME')
local now = tonumber(clock[1]) + tonumber(clock[2])/1000000
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
if redis.call('ZSCORE', KEYS[1], ARGV[3]) then return 1 end
if redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[1]) then return 0 end
redis.call('ZADD', KEYS[1], now + tonumber(ARGV[2]), ARGV[3])
redis.call('EXPIRE', KEYS[1], math.ceil(tonumber(ARGV[2])) + 1)
return 1
"""


async def reserve_concurrency(request: Request, context: AuthContext, settings: Settings) -> None:
    redis: RedisRuntime = request.app.state.redis
    key = f"{settings.redis_prefix}:{{{context.tenant_id}}}:byok:concurrent"
    identity = str(request.state.gateway_request_id)

    # Register cleanup before dispatch: a timeout or disconnect may lose a successful reply.
    request.state.byok_slot = (key, identity)
    remaining = settings.request_deadline_seconds - (
        time.perf_counter() - request.state.gateway_started_at
    )
    try:
        async with asyncio.timeout(max(0, remaining)):
            result = await redis.lease_command(
                "EVAL",
                CONCURRENCY_RESERVE,
                1,
                key,
                str(settings.byok_max_concurrent),
                str(settings.request_deadline_seconds + 5),
                identity,
            )
    except TimeoutError:
        raise GatewayError(504, "Request deadline exceeded.", "request_deadline_exceeded") from None
    if result is None:
        raise GatewayError(503, "Concurrency limiter unavailable.", "redis_unavailable")
    if not result:
        request.state.byok_slot = None
        raise GatewayError(429, "Workspace concurrency limit reached.", "concurrency_limit")


class TenantProvider(LLMProvider):
    def __init__(
        self,
        connection: ProviderConnection,
        sessions: SessionFactory,
        settings: Settings,
        client: httpx.AsyncClient,
    ) -> None:
        self.tenant_id = connection.tenant_id
        self.connection_id = connection.id
        self.revision = connection.revision
        self.sessions, self.settings, self.client = sessions, settings, client

    async def adapter(self, model: str) -> LLMProvider:
        async with self.sessions() as db:
            row = await db.scalar(
                select(ProviderConnection)
                .join(Tenant)
                .where(
                    ProviderConnection.id == self.connection_id,
                    ProviderConnection.tenant_id == self.tenant_id,
                    ProviderConnection.revision == self.revision,
                    ProviderConnection.enabled.is_(True),
                    ProviderConnection.platform_disabled.is_(False),
                    Tenant.status == "active",
                    Tenant.credential_mode == "byok",
                )
            )
            if (
                row is None
                or model not in row.discovered_models
                or not await active_customer_owner(db, self.tenant_id)
            ):
                raise ProviderAuthError()
            if (
                row.status == "mock_verified"
                and self.settings.byok_mock_enabled
                and self.settings.app_env != "production"
            ):
                outputs = {
                    "byok-demo-small": ["0"],
                    "byok-demo-medium": ["0"],
                    "byok-demo-powerful": ["42"],
                }.get(model)
                script = MockScript(outputs=outputs) if outputs else None
                return MockProvider(self.settings.mock_latency_ms, script=script)
            if row.status != "verified" or self.settings.byok_mock_enabled:
                raise ProviderAuthError()
            try:
                key = CredentialEncryption.from_settings(self.settings).decrypt(
                    row.encrypted_key, row.tenant_id, row.id, row.provider, row.key_version
                )
            except ValueError:
                raise ProviderAuthError() from None
            adapter = {"gemini": GeminiProvider, "groq": GroqProvider, "openai": OpenAIProvider}[
                row.provider
            ]
            return adapter(
                self.client,
                key,
                getattr(self.settings, f"{row.provider}_base_url"),
                getattr(self.settings, f"{row.provider}_connect_timeout"),
                getattr(self.settings, f"{row.provider}_read_timeout"),
            )

    async def complete(self, request: ProviderRequest) -> NormalizedResponse:
        adapter = await self.adapter(request.upstream_model)
        return await adapter.complete(request)

    async def stream(self, request: ProviderRequest) -> AsyncGenerator[NormalizedChunk, None]:
        adapter = await self.adapter(request.upstream_model)
        async with aclosing(adapter.stream(request)) as chunks:
            async for chunk in chunks:
                yield chunk


def eligible_registry(
    registry: ModelRegistry,
    connections: list[ProviderConnection],
    allowed: tuple[str, ...] | None,
    fallback_models: list[str] | None = None,
) -> tuple[ModelRegistry, dict[str, ProviderConnection]]:
    models: list[ModelEntry] = []
    targets: dict[str, ProviderConnection] = {}
    for model in registry.models:
        routes: list[Deployment] = []
        if model.enabled and (allowed is None or model.name in allowed):
            for deployment in model.routes():
                for connection in connections:
                    if (
                        deployment.enabled
                        and connection.provider == deployment.provider
                        and deployment.upstream_model in connection.discovered_models
                    ):
                        identifier = f"byok-{connection.id.hex}-{connection.revision}"
                        if any(d.id == identifier for d in routes):
                            continue
                        routes.append(
                            deployment.model_copy(
                                update={
                                    "id": identifier,
                                    "api_key_env": None,
                                    "base_url": None,
                                    "max_concurrency": min(deployment.max_concurrency or 5, 5),
                                }
                            )
                        )
                        targets[identifier] = connection
        models.append(
            model.model_copy(update={"deployments": routes or None, "enabled": bool(routes)})
        )
    enabled = {model.name for model in models if model.enabled}
    models = [
        model.model_copy(
            update={
                "fallbacks": [
                    fallback.name
                    for fallback in registry.chain(original)[1:]
                    if fallback.name in enabled
                    and (fallback_models is None or fallback.name in fallback_models)
                ],
            }
        )
        for model, original in zip(models, registry.models, strict=True)
    ]
    return registry.model_copy(update={"models": models}), targets


async def scoped_gateway(request: Request, context: AuthContext) -> tuple[Gateway, AuthContext]:
    settings: Settings = request.app.state.settings
    sessions: SessionFactory = request.app.state.database.sessions
    original: Gateway = request.app.state.gateway
    async with sessions() as db:
        tenant = await db.get(Tenant, context.tenant_id)
        if (
            tenant is None
            or tenant.status != "active"
            or not settings.byok_enabled
            or not await active_customer_owner(db, context.tenant_id)
        ):
            raise GatewayError(403, "Workspace is unavailable.", "workspace_unavailable")
        settings = WorkspacePolicy.model_validate(tenant.byok_policy).restrict(settings)
        statuses = (
            ["mock_verified"]
            if settings.byok_mock_enabled and settings.app_env != "production"
            else ["verified"]
        )
        connections = list(
            await db.scalars(
                select(ProviderConnection)
                .where(
                    ProviderConnection.tenant_id == context.tenant_id,
                    ProviderConnection.enabled.is_(True),
                    ProviderConnection.platform_disabled.is_(False),
                    ProviderConnection.status.in_(statuses),
                    ProviderConnection.provider.in_(settings.byok_allowed_providers),
                )
                .order_by(ProviderConnection.id)
            )
        )
    allowed = context.allowed_models
    if settings.byok_allowed_models is not None:
        allowed = tuple(
            name for name in settings.byok_allowed_models if allowed is None or name in allowed
        )
    registry, targets = eligible_registry(
        original.models, connections, allowed, tenant.byok_fallback_models
    )
    providers: dict[str, LLMProvider] = {
        f"deployment:{identity}": TenantProvider(
            connection, sessions, settings, request.app.state.http_client
        )
        for identity, connection in targets.items()
    }
    stamp = hashlib.sha256(
        repr(
            (
                [(str(c.id), c.revision) for c in connections],
                [m.name for m in registry.models if m.enabled],
                [
                    (m.name, m.tier, m.fallbacks, m.cache_version)
                    for m in registry.models
                    if m.enabled
                ],
            )
        ).encode()
    ).hexdigest()[:32]
    mode = context.cache_mode
    if mode in ("semantic", "semantic_shadow") and settings.cache_embedder == "fake":
        mode = "exact"
    elif mode == "semantic" and not settings.byok_semantic_serving_enabled:
        mode = "semantic_shadow"
    context = replace(
        context,
        allowed_models=tuple(m.name for m in registry.models if m.enabled),
        provider_config_version=":byok:" + stamp,
        judge_mode="off",
        routing_engine="rules",
        cache_mode=mode,
        similarity_threshold=max(
            context.similarity_threshold or Decimal("0"),
            Decimal(str(settings.cache_similarity_threshold)),
            Decimal("0.95"),
        ),
        key_rpm=min(context.key_rpm or settings.byok_max_rpm, settings.byok_max_rpm),
        key_tpm=min(context.key_tpm or settings.byok_max_tpm, settings.byok_max_tpm),
        tenant_rpm=min(context.tenant_rpm or settings.byok_max_rpm, settings.byok_max_rpm),
        tenant_tpm=min(context.tenant_tpm or settings.byok_max_tpm, settings.byok_max_tpm),
        resolved_limits=None,
        cache_max_ttl_seconds=min(
            context.cache_max_ttl_seconds or settings.cache_max_ttl_seconds,
            settings.cache_max_ttl_seconds,
        ),
    )
    health = request.app.state.byok_health
    available = set(targets)
    gateway = Gateway(
        registry,
        providers,
        settings,
        selector=BalancedSelector(
            registry, health, available, breaker_enabled=settings.health.enabled
        ),
        executor=Executor(providers, settings, health=health),
    )
    gateway.router.health = {identity: await health.snapshot(identity) for identity in available}
    gateway.router.deadline_ms = (
        max(
            0,
            settings.request_deadline_seconds
            - (time.perf_counter() - request.state.gateway_started_at),
        )
        * 1000
    )
    gateway.cache, gateway.limits = original.cache, original.limits
    if request.url.path in ("/v1/chat/completions", "/customer/playground"):
        await reserve_concurrency(request, context, settings)
    return gateway, context
