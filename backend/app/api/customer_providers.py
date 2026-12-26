import asyncio
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer_auth import Mutation, User, ip, service
from app.core.errors import GatewayError
from app.db.models import AdminAuditLog, ProviderConnection, Tenant
from app.registry.models import ModelRegistry
from app.services.byok_policy import WorkspacePolicy
from app.services.credential_encryption import CredentialEncryption

router = APIRouter(prefix="/customer/providers", tags=["Customer provider connections"])
Provider = Literal["openai", "gemini", "groq"]


class CreateConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Provider
    display_name: str = Field(min_length=1, max_length=100)
    api_key: SecretStr = Field(min_length=12, max_length=4096)


class UpdateConnection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    api_key: SecretStr | None = Field(default=None, min_length=12, max_length=4096)


class ConnectionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    provider: Provider
    display_name: str
    masked_key: str
    status: str
    enabled: bool
    platform_disabled: bool
    discovered_models: list[str]
    verified_at: datetime | None
    verification_error: str | None
    created_at: datetime
    updated_at: datetime


def encryption(request: Request) -> CredentialEncryption:
    settings = service(request).settings
    if not settings.byok_enabled:
        raise GatewayError(403, "Provider connections are unavailable.", "byok_disabled")
    return CredentialEncryption.from_settings(settings)


async def owned(db: AsyncSession, user: User, connection_id: UUID) -> ProviderConnection:
    row = await db.scalar(
        select(ProviderConnection)
        .where(
            ProviderConnection.id == connection_id,
            ProviderConnection.tenant_id == user.tenant_id,
        )
        .with_for_update()
    )
    if row is None:
        raise GatewayError(404, "Connection not found.", "connection_not_found")
    return row


def audit(db: AsyncSession, user: User, request: Request, action: str, target: UUID) -> None:
    db.add(
        AdminAuditLog(
            actor=str(user.user_id),
            actor_type="customer",
            action=action,
            target_type=action.split(".", 1)[0],
            target_id=str(target),
            tenant_id=user.tenant_id,
            request_id=getattr(request.state, "request_id", "unknown"),
            outcome="success",
        )
    )


@router.get("")
async def connections(user: User, request: Request) -> list[ConnectionView]:
    encryption(request)
    async with service(request).sessions() as db:
        rows = await db.scalars(
            select(ProviderConnection)
            .where(ProviderConnection.tenant_id == user.tenant_id)
            .order_by(ProviderConnection.created_at)
        )
        return [ConnectionView.model_validate(row) for row in rows]


@router.post("", dependencies=[Mutation], status_code=201)
async def create(data: CreateConnection, user: User, request: Request) -> ConnectionView:
    crypto = encryption(request)
    if data.provider not in service(request).settings.byok_allowed_providers:
        raise GatewayError(403, "Provider disabled by platform policy.", "provider_forbidden")
    identifier = uuid4()
    key = data.api_key.get_secret_value()
    try:
        async with service(request).sessions.begin() as db:
            tenant = await db.get(Tenant, user.tenant_id, with_for_update=True)
            if tenant is None or tenant.status != "active":
                raise GatewayError(403, "Workspace is unavailable.", "workspace_unavailable")
            policy = WorkspacePolicy.model_validate(tenant.byok_policy).restrict(
                service(request).settings
            )
            if data.provider not in policy.byok_allowed_providers:
                raise GatewayError(
                    403, "Provider disabled by platform policy.", "provider_forbidden"
                )
            count = await db.scalar(
                select(func.count())
                .select_from(ProviderConnection)
                .where(ProviderConnection.tenant_id == user.tenant_id)
            )
            if count is None or count >= policy.byok_max_connections:
                raise GatewayError(409, "Connection limit reached.", "connection_limit")
            row = ProviderConnection(
                id=identifier,
                tenant_id=user.tenant_id,
                provider=data.provider,
                display_name=data.display_name.strip(),
                masked_key="••••" + key[-4:],
                encrypted_key=crypto.encrypt(key, user.tenant_id, identifier, data.provider),
                key_version=crypto.current,
            )
            if not row.display_name:
                raise GatewayError(400, "Connection name is required.", "invalid_connection_name")
            db.add(row)
            audit(db, user, request, "provider.create", identifier)
            await db.flush()
            return ConnectionView.model_validate(row)
    except IntegrityError:
        raise GatewayError(409, "Connection name already exists.", "connection_conflict") from None


@router.patch("/{connection_id}", dependencies=[Mutation])
async def change(
    connection_id: UUID, data: UpdateConnection, user: User, request: Request
) -> ConnectionView:
    crypto = encryption(request)
    async with service(request).sessions.begin() as db:
        row = await owned(db, user, connection_id)
        if row.platform_disabled and data.enabled:
            raise GatewayError(403, "Connection disabled by platform policy.", "provider_forbidden")
        if data.api_key is not None:
            key = data.api_key.get_secret_value()
            row.encrypted_key = crypto.encrypt(key, row.tenant_id, row.id, row.provider)
            row.masked_key = "••••" + key[-4:]
            row.key_version = crypto.current
            row.status = "unverified"
            row.discovered_models = []
            row.verified_at = None
            row.verification_error = None
        if data.enabled is not None:
            row.enabled = data.enabled
        row.revision += 1
        row.updated_at = datetime.now(UTC)
        audit(db, user, request, "provider.replace" if data.api_key else "provider.update", row.id)
        return ConnectionView.model_validate(row)


@router.delete("/{connection_id}", dependencies=[Mutation], status_code=204)
async def delete(connection_id: UUID, user: User, request: Request) -> None:
    encryption(request)
    async with service(request).sessions.begin() as db:
        row = await owned(db, user, connection_id)
        audit(db, user, request, "provider.delete", row.id)
        await db.delete(row)


async def discover(request: Request, provider: str, key: str) -> tuple[str, list[str], str | None]:
    settings = service(request).settings
    registry: ModelRegistry = request.app.state.gateway.models
    supported = {
        d.upstream_model
        for m in registry.models
        if m.enabled
        for d in m.routes()
        if d.enabled and d.provider == provider
    }
    if settings.byok_mock_enabled and settings.app_env != "production":
        return "mock_verified", sorted(supported), None
    client: httpx.AsyncClient = request.app.state.http_client
    endpoint = getattr(settings, f"{provider}_base_url").rstrip("/") + "/models"
    try:
        async with asyncio.timeout(8):
            response = await client.get(
                endpoint,
                headers={"Authorization": f"Bearer {key}"},
                timeout=5,
                follow_redirects=False,
            )
        if response.status_code in (401, 403):
            return "failed", [], "invalid_credentials"
        if response.status_code == 400:
            return "failed", [], "provider_rejected_request"
        if response.status_code == 429:
            return "failed", [], "rate_limited"
        if not response.is_success:
            return "failed", [], "provider_unavailable"
        data = response.json()["data"]
        if not isinstance(data, list):
            raise ValueError("Invalid provider model list")
        models = {
            m["id"].removeprefix("models/") if provider == "gemini" else m["id"]
            for m in data
            if isinstance(m.get("id"), str) and m.get("active") is not False
        }
        compatible = sorted(supported & models)
        return "verified", compatible, None if compatible else "no_compatible_models"
    except (httpx.HTTPError, TimeoutError, ValueError, TypeError, KeyError, AttributeError):
        return "failed", [], "verification_unavailable"


@router.post("/{connection_id}/verify", dependencies=[Mutation])
async def verify_connection(connection_id: UUID, user: User, request: Request) -> ConnectionView:
    crypto = encryption(request)
    auth = service(request)
    await auth.throttle("connection-verify", str(user.user_id), ip(request))
    async with auth.sessions.begin() as db:
        row = await owned(db, user, connection_id)
        if not row.enabled or row.platform_disabled:
            raise GatewayError(409, "Enable the connection first.", "connection_disabled")
        if row.provider not in auth.settings.byok_allowed_providers:
            raise GatewayError(403, "Provider disabled by platform policy.", "provider_forbidden")
        tenant = await db.get(Tenant, user.tenant_id)
        if tenant is None or tenant.status != "active":
            raise GatewayError(403, "Workspace is unavailable.", "workspace_unavailable")
        if (
            row.provider
            not in WorkspacePolicy.model_validate(tenant.byok_policy)
            .restrict(auth.settings)
            .byok_allowed_providers
        ):
            raise GatewayError(403, "Provider disabled by platform policy.", "provider_forbidden")
        revision = row.revision
        try:
            key = crypto.decrypt(
                row.encrypted_key, row.tenant_id, row.id, row.provider, row.key_version
            )
        except ValueError:
            raise GatewayError(503, "Credential unavailable.", "credential_unavailable") from None
        provider = row.provider
    status, models, error = await discover(request, provider, key)
    async with auth.sessions.begin() as db:
        row = await owned(db, user, connection_id)
        if row.revision != revision:
            raise GatewayError(409, "Connection changed. Test again.", "connection_changed")
        row.status = status
        row.discovered_models = models
        row.verification_error = error
        row.verified_at = datetime.now(UTC)
        row.updated_at = row.verified_at
        row.revision += 1
        audit(db, user, request, "provider.verify", row.id)
        return ConnectionView.model_validate(row)
