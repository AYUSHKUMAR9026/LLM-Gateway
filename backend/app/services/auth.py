import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from app.core.auth import AuthContext
from app.core.config import Settings
from app.core.errors import GatewayError
from app.core.keys import key_prefix, verify_key
from app.db.session import SessionFactory
from app.quality.settings import QualitySettings
from app.repositories.keys import KeyRepository
from app.services.usage_logger import UsageLogger


@dataclass(frozen=True)
class KeySnapshot:
    context: AuthContext
    digest: str
    status: str
    tenant_status: str
    expires_at: datetime | None


class Authenticator:
    def __init__(self, sessions: SessionFactory, settings: Settings, activity: UsageLogger) -> None:
        self.sessions, self.settings, self.activity = sessions, settings, activity
        self.cache: dict[str, tuple[float, KeySnapshot]] = {}

    def evict(self, *, tenant_id: UUID | None = None, key_id: UUID | None = None) -> None:
        for prefix, (_, snapshot) in list(self.cache.items()):
            if snapshot.context.tenant_id == tenant_id or snapshot.context.api_key_id == key_id:
                self.cache.pop(prefix, None)

    async def lookup(self, prefix: str) -> KeySnapshot | None:
        now = time.monotonic()
        cached = self.cache.get(prefix)
        if cached and cached[0] > now:
            return cached[1]
        self.cache.pop(prefix, None)
        async with self.sessions() as session:
            row = await KeyRepository(session).lookup(prefix)
            if row is None:
                return None
            key, tenant = row
            if tenant.credential_mode == "byok":
                # BYOK execution remains closed until tenant-owned resolution is wired.
                return None
            snapshot = KeySnapshot(
                AuthContext(
                    tenant.id,
                    tenant.slug,
                    key.id,
                    tuple(tenant.allowed_models) if tenant.allowed_models is not None else None,
                    key.rpm_limit,
                    key.tpm_limit,
                    tenant.rpm_limit,
                    tenant.tpm_limit,
                    tenant.monthly_budget,
                    tenant.budget_enforcement,
                    tuple(tenant.budget_warn_thresholds),
                    cache_mode=tenant.cache_mode,
                    cache_scope=tenant.cache_scope,
                    cache_ttl_seconds=tenant.cache_ttl_seconds,
                    freshness_policy=tenant.freshness_policy,
                    cache_max_ttl_seconds=tenant.cache_max_ttl_seconds,
                    allow_self_service_invalidation=tenant.allow_self_service_invalidation,
                    similarity_threshold=tenant.similarity_threshold,
                    routing_mode=tenant.routing_mode,
                    routing_policy=tenant.routing_policy,
                    routing_default_tier=tenant.routing_default_tier,
                    routing_engine=tenant.routing_engine,
                    **{name: getattr(tenant, name) for name in QualitySettings.model_fields},
                ),
                key.key_hash,
                key.status,
                tenant.status,
                key.expires_at,
            )
        from app.services.limits import effective_limits

        snapshot = replace(
            snapshot,
            context=replace(
                snapshot.context,
                resolved_limits=tuple(effective_limits(snapshot.context, self.settings)),
            ),
        )
        if self.settings.auth_cache_ttl:
            if len(self.cache) >= self.settings.auth_cache_max_entries:
                self.cache.pop(next(iter(self.cache)))
            self.cache[prefix] = (now + self.settings.auth_cache_ttl, snapshot)
        return snapshot

    async def authenticate(self, raw: str) -> AuthContext:
        prefix = key_prefix(raw)
        invalid = GatewayError(
            401, "Invalid or missing API key.", "invalid_api_key", "authentication_error"
        )
        if prefix is None:
            raise invalid
        try:
            snapshot = await self.lookup(prefix)
        except SQLAlchemyError as exc:
            raise GatewayError(
                503, "Authentication is temporarily unavailable.", "auth_unavailable"
            ) from exc
        # Always perform a digest comparison, including unknown prefixes.
        valid = verify_key(
            raw,
            snapshot.digest if snapshot else "0" * 64,
            self.settings.key_hash_secret.get_secret_value(),
        )
        if not valid or snapshot is None or snapshot.status != "active":
            raise invalid
        if snapshot.expires_at and snapshot.expires_at <= datetime.now(UTC):
            raise invalid
        if snapshot.tenant_status != "active":
            raise GatewayError(403, "Access is forbidden.", "tenant_suspended", "permission_error")
        self.activity.touch(snapshot.context.api_key_id)
        return snapshot.context


def model_allowed(context: AuthContext, alias: str) -> bool:
    return context.allowed_models is None or alias in context.allowed_models
