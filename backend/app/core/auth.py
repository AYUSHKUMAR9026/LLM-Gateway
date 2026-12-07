import secrets
from dataclasses import dataclass
from uuid import UUID

from fastapi import Request

from app.core.config import Settings
from app.core.errors import GatewayError


@dataclass(frozen=True)
class AuthContext:
    tenant_id: UUID
    tenant_slug: str
    api_key_id: UUID
    allowed_models: tuple[str, ...] | None


async def authenticate(request: Request) -> AuthContext:
    parts = request.headers.get("Authorization", "").split()
    token = parts[1] if len(parts) == 2 and parts[0].lower() == "bearer" else ""
    context: AuthContext = await request.app.state.authenticator.authenticate(token)
    request.state.auth_context = context
    return context


async def authenticate_admin(request: Request) -> None:
    settings: Settings = request.app.state.settings
    parts = request.headers.get("Authorization", "").split()
    token = parts[1] if len(parts) == 2 and parts[0].lower() == "bearer" else ""
    if not secrets.compare_digest(token.encode(), settings.admin_token.get_secret_value().encode()):
        raise GatewayError(
            401, "Invalid or missing admin token.", "invalid_admin_token", "authentication_error"
        )
