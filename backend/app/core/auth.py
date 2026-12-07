import secrets
from dataclasses import dataclass

from fastapi import Request

from app.core.config import Settings
from app.core.errors import GatewayError


@dataclass(frozen=True)
class AuthContext:
    subject: str


async def authenticate(request: Request) -> AuthContext:
    settings: Settings = request.app.state.settings
    parts = request.headers.get("Authorization", "").split()
    token = parts[1] if len(parts) == 2 and parts[0].lower() == "bearer" else ""
    if not secrets.compare_digest(
        token.encode("utf-8"), settings.gateway_api_key.get_secret_value().encode("utf-8")
    ):
        raise GatewayError(
            401, "Invalid or missing API key.", "invalid_api_key", "authentication_error"
        )
    return AuthContext(subject="master")
