import asyncio
import secrets
import time
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from fastapi import Request

from app.core.config import Settings
from app.observability.correlation import update
from app.observability.timing import mark
from app.providers.errors import RequestDeadlineExceeded


@dataclass(frozen=True)
class AuthContext:
    tenant_id: UUID
    tenant_slug: str
    api_key_id: UUID
    allowed_models: tuple[str, ...] | None
    key_rpm: int | None = None
    key_tpm: int | None = None
    tenant_rpm: int | None = None
    tenant_tpm: int | None = None
    monthly_budget: Decimal | None = None
    budget_enforcement: str = "soft"
    budget_warn_thresholds: tuple[int, ...] = (80, 95)
    resolved_limits: tuple[int, ...] | None = None
    cache_mode: str = "off"
    cache_scope: str = "tenant"
    cache_ttl_seconds: int | None = None
    freshness_policy: str = "standard"
    cache_max_ttl_seconds: int | None = None
    allow_self_service_invalidation: bool = True
    similarity_threshold: Decimal | None = None
    routing_mode: str = "off"
    routing_policy: str = "balanced"
    routing_default_tier: str = "powerful"
    routing_engine: str = "rules"
    cascade_mode: str = "off"
    cascade_max_escalations: int = 1
    on_uncertain: str = "accept"
    judge_mode: str = "off"
    judge_sample_rate: float = 0.01
    judge_model: str | None = None
    judge_max_per_minute: int = 2
    judge_timeout: float = 10
    quality_sampling_rate: float = 1
    cascade_adaptive_bypass: bool = False
    credential_mode: str = "operator"
    provider_config_version: str = ""


async def authenticate(request: Request) -> AuthContext:
    parts = request.headers.get("Authorization", "").split()
    token = parts[1] if len(parts) == 2 and parts[0].lower() == "bearer" else ""
    if request.url.path == "/v1/chat/completions":
        remaining = request.app.state.settings.request_deadline_seconds - (
            time.perf_counter() - request.state.gateway_started_at
        )
        try:
            context: AuthContext = await asyncio.wait_for(
                request.app.state.authenticator.authenticate(token), max(0, remaining)
            )
        except TimeoutError:
            raise RequestDeadlineExceeded() from None
    else:
        context = await request.app.state.authenticator.authenticate(token)
    request.state.auth_context = context
    if context.credential_mode == "byok":
        from app.services.byok_gateway import scoped_gateway

        remaining = request.app.state.settings.request_deadline_seconds - (
            time.perf_counter() - request.state.gateway_started_at
        )
        try:
            gateway, context = await asyncio.wait_for(
                scoped_gateway(request, context), max(0, remaining)
            )
        except TimeoutError:
            raise RequestDeadlineExceeded() from None
        request.state.customer_gateway = gateway
        request.state.auth_context = context
    update(tenant_slug=context.tenant_slug)
    mark("route")
    return context


async def authenticate_admin(request: Request) -> None:
    settings: Settings = request.app.state.settings
    parts = request.headers.get("Authorization", "").split()
    token = parts[1] if len(parts) == 2 and parts[0].lower() == "bearer" else ""
    if not secrets.compare_digest(token.encode(), settings.admin_token.get_secret_value().encode()):
        principal = await request.app.state.admin_auth.authenticate(token)
        request.state.admin_actor = principal.username
        request.state.admin_actor_type = "session"
    else:
        request.state.admin_actor = "static-admin-token"
        request.state.admin_actor_type = "token"
