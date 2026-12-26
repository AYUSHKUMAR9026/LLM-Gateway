"""Construct request-scoped execution targets from verified tenant connections."""

import hashlib
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import replace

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
from app.services.balancing import BalancedSelector
from app.services.credential_encryption import CredentialEncryption
from app.services.executor import Executor
from app.services.gateway import Gateway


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
            if row is None or model not in row.discovered_models:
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
        if tenant is None or tenant.status != "active" or not settings.byok_enabled:
            raise GatewayError(403, "Workspace is unavailable.", "workspace_unavailable")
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
    registry, targets = eligible_registry(original.models, connections, allowed)
    providers: dict[str, LLMProvider] = {
        f"deployment:{identity}": TenantProvider(
            connection, sessions, settings, request.app.state.provider_http
        )
        for identity, connection in targets.items()
    }
    stamp = hashlib.sha256(
        repr(
            (
                [(str(c.id), c.revision) for c in connections],
                [m.name for m in registry.models if m.enabled],
            )
        ).encode()
    ).hexdigest()[:32]
    context = replace(
        context,
        allowed_models=tuple(m.name for m in registry.models if m.enabled),
        provider_config_version=":byok:" + stamp,
        judge_mode="off",
        routing_engine="rules",
        cache_mode=context.cache_mode if context.cache_mode in ("off", "exact") else "off",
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
    gateway.cache, gateway.limits = original.cache, original.limits
    return gateway, context
