import logging
from uuid import UUID

from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.errors import GatewayError
from app.core.keys import generate_key, hash_key
from app.db.session import SessionFactory
from app.registry.models import ModelRegistry
from app.repositories.keys import KeyRepository
from app.repositories.tenants import TenantRepository
from app.schemas.admin import (
    KeyCreate,
    KeyCreated,
    KeyView,
    TenantCachePatch,
    TenantCreate,
    TenantPatch,
    TenantView,
)
from app.services.auth import Authenticator
from app.services.calibration import CALIBRATION
from app.services.invalidation import AuthInvalidation


def missing() -> GatewayError:
    return GatewayError(404, "The requested resource does not exist.", "not_found")


def conflict() -> GatewayError:
    return GatewayError(409, "The resource already exists.", "conflict")


class AdminService:
    def __init__(
        self,
        sessions: SessionFactory,
        settings: Settings,
        models: ModelRegistry,
        authenticator: Authenticator | None = None,
        invalidation: AuthInvalidation | None = None,
    ) -> None:
        self.sessions, self.settings, self.models = sessions, settings, models
        self.authenticator = authenticator
        self.invalidation = invalidation

    def validate_models(self, names: list[str] | None) -> None:
        aliases = {model.name for model in self.models.models}
        if names is not None and (
            len(set(names)) != len(names) or any(n not in aliases for n in names)
        ):
            raise GatewayError(
                400,
                "allowed_models must contain unique registry aliases.",
                "invalid_allowed_models",
            )

    async def create_tenant(self, data: TenantCreate) -> TenantView:
        self.validate_models(data.allowed_models)
        try:
            async with self.sessions.begin() as session:
                tenant = await TenantRepository(session).create(
                    **data.model_dump(), cache_mode=self.settings.cache_default_mode
                )
                return TenantView.model_validate(tenant)
        except IntegrityError as exc:
            raise conflict() from exc

    async def tenant(self, tenant_id: UUID) -> TenantView:
        async with self.sessions() as session:
            tenant = await TenantRepository(session).get(tenant_id)
            if tenant is None:
                raise missing()
            return TenantView.model_validate(tenant)

    async def update_tenant(self, tenant_id: UUID, data: TenantPatch) -> TenantView:
        self.validate_models(data.allowed_models)
        async with self.sessions.begin() as session:
            repo = TenantRepository(session)
            tenant = await repo.get(tenant_id)
            if tenant is None:
                raise missing()
            tenant = await repo.update(tenant, data.model_dump(exclude_unset=True))
            result = TenantView.model_validate(tenant)
        if self.authenticator:
            self.authenticator.evict(tenant_id=tenant_id)
        if self.invalidation:
            await self.invalidation.invalidate(tenant_id=tenant_id)
        return result

    async def update_cache(self, tenant_id: UUID, data: TenantCachePatch) -> TenantView:
        if data.threshold is not None and float(data.threshold) < CALIBRATION["accept_threshold"]:
            if not data.force:
                raise GatewayError(
                    400,
                    f"threshold must be at least {CALIBRATION['accept_threshold']}; "
                    "pass force=true to accept the false-hit risk.",
                    "below_calibrated_threshold",
                )
            logging.getLogger("gateway").warning(
                "tenant_cache_threshold_forced",
                extra={"tenant_id": str(tenant_id), "threshold": str(data.threshold)},
            )
        mapping = {
            "freshness_policy": "freshness_policy",
            "cache_max_ttl_seconds": "cache_max_ttl_seconds",
            "allow_self_service_invalidation": "allow_self_service_invalidation",
            "mode": "cache_mode",
            "scope": "cache_scope",
            "ttl": "cache_ttl_seconds",
            "threshold": "similarity_threshold",
        }
        async with self.sessions.begin() as session:
            repo = TenantRepository(session)
            tenant = await repo.get(tenant_id)
            if tenant is None:
                raise missing()
            await repo.update(
                tenant,
                {
                    mapping[k]: v
                    for k, v in data.model_dump(exclude_unset=True, exclude={"force"}).items()
                },
            )
            result = TenantView.model_validate(tenant)
        if self.authenticator:
            self.authenticator.evict(tenant_id=tenant_id)
        if self.invalidation:
            await self.invalidation.invalidate(tenant_id=tenant_id)
        return result

    async def create_key(self, tenant_id: UUID, data: KeyCreate) -> KeyCreated:
        prefix, raw = generate_key()
        try:
            async with self.sessions.begin() as session:
                if await TenantRepository(session).get(tenant_id) is None:
                    raise missing()
                key = await KeyRepository(session).create(
                    tenant_id,
                    data.name,
                    prefix,
                    hash_key(raw, self.settings.key_hash_secret.get_secret_value()),
                    data.expires_at,
                )
                return KeyCreated(**KeyView.model_validate(key).model_dump(), key=raw)
        except IntegrityError as exc:
            raise conflict() from exc

    async def revoke(self, key_id: UUID) -> KeyView:
        async with self.sessions.begin() as session:
            key = await KeyRepository(session).revoke(key_id)
            if key is None:
                raise missing()
            result = KeyView.model_validate(key)
        if self.authenticator:
            self.authenticator.evict(key_id=key_id)
        if self.invalidation:
            await self.invalidation.invalidate(key_id=key_id)
        return result

    async def seed(self, semantic_cache: bool = False) -> KeyCreated:
        # PostgreSQL conflict handling makes repeated/concurrent seed runs tenant-idempotent.
        async with self.sessions.begin() as session:
            tenant = await TenantRepository(session).ensure_demo()
            tenant_id = tenant.id
            if semantic_cache:
                await TenantRepository(session).update(tenant, {"cache_mode": "semantic"})
        if semantic_cache:
            await self.update_cache(tenant_id, TenantCachePatch(mode="semantic"))
        return await self.create_key(tenant_id, KeyCreate(name="seed"))
