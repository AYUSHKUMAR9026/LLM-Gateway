import asyncio
import base64
import json
import os
import secrets
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import httpx
import pytest
import respx
from conftest import TEST_KEY
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Request, Response
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.customer_auth import customer_user
from app.api.customer_workspace import connection_name
from app.core.config import Settings
from app.core.errors import GatewayError
from app.core.keys import generate_key, hash_key
from app.db.models import (
    APIKey,
    CustomerActionToken,
    CustomerSession,
    CustomerUser,
    ProviderConnection,
    Tenant,
)
from app.main import create_app
from app.providers.errors import ProviderAuthError
from app.registry.models import ModelRegistry
from app.schemas.dashboard import RequestView
from app.services.byok_gateway import TenantProvider, eligible_registry
from app.services.credential_encryption import CredentialEncryption
from app.services.customer_auth import CustomerPrincipal


def verified_customer(client: TestClient, tmp_path: Path, email: str) -> dict[str, Any]:
    assert register(client, email).status_code == 202
    assert (
        client.post(
            "/auth/customer/verify-email", headers=ORIGIN, json={"token": latest_token(tmp_path)}
        ).status_code
        == 200
    )
    assert login(client, email).status_code == 200
    return cast(dict[str, Any], client.get("/auth/customer/me").json())


def test_connection_races_and_unavailable_credentials(
    customer_client: TestClient, tmp_path: Path, settings: Settings
) -> None:
    client = customer_client
    app = cast(FastAPI, client.app)
    state = app.state
    assert client.portal is not None
    info = verified_customer(client, tmp_path, "connection-race@example.com")
    tenant_id = UUID(info["tenant_id"])
    payload = {"provider": "gemini", "display_name": "Private", "api_key": "mock-secret-123456"}
    identity = UUID(client.post("/customer/providers", headers=ORIGIN, json=payload).json()["id"])
    path = f"/customer/providers/{identity}"
    assert client.post(path + "/verify", headers=ORIGIN).status_code == 200

    async def update_connection(**values: Any) -> None:
        async with state.database.sessions.begin() as db:
            await db.execute(
                update(ProviderConnection).where(ProviderConnection.id == identity).values(**values)
            )

    async def check_adapters() -> None:
        async with state.database.sessions() as db:
            row = await db.get(ProviderConnection, identity)
            assert row is not None
        provider = TenantProvider(row, state.database.sessions, settings, state.http_client)
        with pytest.raises(ProviderAuthError):
            await provider.adapter("unsupported")
        settings.byok_mock_enabled = False
        with pytest.raises(ProviderAuthError):
            await provider.adapter("gemini-2.5-flash")
        await update_connection(status="verified", encrypted_key="corrupt")
        with pytest.raises(ProviderAuthError):
            await provider.adapter("gemini-2.5-flash")
        registry = state.gateway.models
        model = next(m for m in registry.models if m.name == "gemini-flash")
        duplicate = model.model_copy(update={"deployments": model.routes() * 2})
        scoped, targets = eligible_registry(
            registry.model_copy(update={"models": [duplicate]}), [row], None
        )
        assert len(scoped.models[0].routes()) == len(targets) == 1

    client.portal.call(check_adapters)
    assert client.post(path + "/verify", headers=ORIGIN).status_code == 503
    assert (
        client.patch(path, headers=ORIGIN, json={"api_key": payload["api_key"]}).status_code == 200
    )
    with respx.mock(assert_all_mocked=True) as mocked:
        mocked.get(settings.gemini_base_url + "/models").mock(
            return_value=Response(200, text="invalid")
        )
        assert (
            client.post(path + "/verify", headers=ORIGIN).json()["verification_error"]
            == "verification_unavailable"
        )

    async def changed(*args: Any) -> tuple[str, list[str], None]:
        await update_connection(revision=99)
        return "verified", ["gemini-2.5-flash"], None

    with patch("app.api.customer_providers.discover", new=changed):
        assert client.post(path + "/verify", headers=ORIGIN).status_code == 409

    async def internal_key() -> str:
        prefix, raw = generate_key()
        async with state.database.sessions.begin() as db:
            db.add(
                APIKey(
                    tenant_id=tenant_id,
                    name="Internal",
                    is_internal=True,
                    key_prefix=prefix,
                    key_hash=hash_key(raw, settings.key_hash_secret.get_secret_value()),
                    status="revoked",
                )
            )
        return raw

    raw = client.portal.call(internal_key)
    assert client.get("/v1/models", headers={"Authorization": "Bearer " + raw}).status_code == 401
    settings.byok_enabled = False
    chat = {"model": "gemini-flash", "messages": [{"role": "user", "content": "hello"}]}
    assert (
        client.post(
            "/customer/playground", headers=ORIGIN, json={"confirmed": True, "chat": chat}
        ).status_code
        == 403
    )
    settings.byok_enabled = True

    async def suspend() -> None:
        async with state.database.sessions.begin() as db:
            await db.execute(
                update(Tenant).where(Tenant.id == tenant_id).values(status="suspended")
            )

    client.portal.call(suspend)
    principal = CustomerPrincipal(
        UUID(info["user_id"]),
        tenant_id,
        UUID(info["session_id"]),
        info["email"],
        "Name",
        "Workspace",
    )
    app.dependency_overrides[customer_user] = lambda: principal
    try:
        assert (
            client.put(
                "/customer/settings", headers=ORIGIN, json={"allowed_models": []}
            ).status_code
            == 403
        )
    finally:
        app.dependency_overrides.clear()


def test_customer_auth_failure_and_email_delivery(
    customer_client: TestClient, tmp_path: Path, settings: Settings
) -> None:
    client = customer_client
    state = cast(FastAPI, client.app).state
    assert client.portal is not None
    settings.customer_registration_enabled = False
    assert register(client, "closed@example.com").status_code == 403
    settings.customer_registration_enabled = True
    assert (
        client.post(
            "/auth/customer/register",
            headers=ORIGIN,
            json={
                "email": "bad@example.com",
                "full_name": "Name",
                "workspace_name": "Workspace",
                "password": PASSWORD,
                "confirm_password": PASSWORD + "different",
            },
        ).status_code
        == 400
    )
    for result, status in ((None, 503), (0, 429)):
        with patch.object(state.customer_auth.redis, "call", new=AsyncMock(return_value=result)):
            assert register(client, "limited@example.com").status_code == status
    assert login(client, "missing@example.com").status_code == 401
    assert (
        client.post(
            "/auth/customer/reset-password",
            headers=ORIGIN,
            json={"token": secrets.token_urlsafe(32), "password": PASSWORD},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/customer/forgot-password", headers=ORIGIN, json={"email": "missing@example.com"}
        ).status_code
        == 202
    )
    email = "resend@example.com"
    assert register(client, email).status_code == 202
    original_token = latest_token(tmp_path)
    assert (
        client.post(
            "/auth/customer/resend-verification", headers=ORIGIN, json={"email": email}
        ).status_code
        == 202
    )
    assert (
        client.post(
            "/auth/customer/verify-email", headers=ORIGIN, json={"token": original_token}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/customer/verify-email", headers=ORIGIN, json={"token": latest_token(tmp_path)}
        ).status_code
        == 200
    )
    assert login(client, email).status_code == 200
    principal = client.get("/auth/customer/me").json()
    assert (
        client.post(
            "/auth/customer/resend-verification", headers=ORIGIN, json={"email": email}
        ).status_code
        == 202
    )
    assert (
        client.patch(
            "/auth/customer/profile",
            headers=ORIGIN,
            json={"full_name": " ", "workspace_name": "Name"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/auth/customer/change-password",
            headers=ORIGIN,
            json={"current_password": "wrong", "new_password": PASSWORD},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/auth/customer/deletion-request",
            headers=ORIGIN,
            json={"password": "wrong", "confirmation": "DELETE MY WORKSPACE"},
        ).status_code
        == 401
    )
    original_get = AsyncSession.get

    async def stale_get(self: AsyncSession, entity: Any, ident: Any, **kwargs: Any) -> Any:
        if entity is CustomerUser and kwargs.get("with_for_update"):
            return None
        return await original_get(self, entity, ident, **kwargs)

    with patch.object(AsyncSession, "get", new=stale_get):
        assert (
            client.post(
                "/auth/customer/change-password",
                headers=ORIGIN,
                json={"current_password": PASSWORD, "new_password": PASSWORD},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/auth/customer/deletion-request",
                headers=ORIGIN,
                json={"password": PASSWORD, "confirmation": "DELETE MY WORKSPACE"},
            ).status_code
            == 401
        )

    async def suspend_workspace() -> None:
        async with state.database.sessions.begin() as db:
            await db.execute(
                update(Tenant)
                .where(Tenant.id == UUID(principal["tenant_id"]))
                .values(status="suspended")
            )

    client.portal.call(suspend_workspace)
    assert login(client, email).status_code == 401
    assert (
        client.post(
            "/auth/customer/forgot-password", headers=ORIGIN, json={"email": email}
        ).status_code
        == 202
    )
    token = latest_token(tmp_path)

    async def suspend_account() -> None:
        async with state.database.sessions.begin() as db:
            await db.execute(
                update(CustomerUser)
                .where(CustomerUser.id == UUID(principal["user_id"]))
                .values(status="suspended")
            )

    client.portal.call(suspend_account)
    assert (
        client.post(
            "/auth/customer/reset-password",
            headers=ORIGIN,
            json={"token": token, "password": PASSWORD},
        ).status_code
        == 401
    )

    settings.customer_email_directory = None
    with pytest.raises(GatewayError, match="Email delivery"):
        state.customer_auth.deliver(email, "verify_email", "test-token")
    settings.customer_smtp_host = "smtp.example.invalid"
    settings.customer_smtp_username = "test"
    settings.customer_smtp_password = SecretStr("test-password")
    with patch("app.services.customer_auth.smtplib.SMTP") as factory:
        smtp = factory.return_value.__enter__.return_value
        state.customer_auth.deliver(email, "verify_email", "test-token")
        smtp.starttls.assert_called_once()
        smtp.login.assert_called_once_with("test", "test-password")
        smtp.send_message.assert_called_once()
    with patch("app.services.customer_auth.smtplib.SMTP", side_effect=OSError):
        with pytest.raises(GatewayError, match="Email delivery"):
            state.customer_auth.deliver(email, "verify_email", "test-token")
        client.portal.call(state.customer_auth.send_action, email, "verify_email", "test-token")


def test_customer_workspace_policy_and_stale_principal(
    customer_client: TestClient, tmp_path: Path, settings: Settings
) -> None:
    client = customer_client
    app = cast(FastAPI, client.app)
    state = app.state
    assert client.portal is not None
    info = verified_customer(client, tmp_path, "policy@example.com")
    tenant_id = UUID(info["tenant_id"])
    principal = CustomerPrincipal(
        UUID(info["user_id"]),
        tenant_id,
        UUID(info["session_id"]),
        info["email"],
        "Name",
        "Workspace",
    )
    admin = {"Authorization": "Bearer " + settings.admin_token.get_secret_value()}
    assert (
        client.patch(
            f"/admin/customers/{uuid4()}/status", headers=admin, json={"status": "suspended"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/admin/customers/{tenant_id}/providers/{uuid4()}/disable", headers=admin
        ).status_code
        == 404
    )
    payload = {"provider": "gemini", "display_name": "Private", "api_key": "mock-test-secret"}
    settings.byok_enabled = False
    assert client.get("/customer/models").status_code == 403
    settings.byok_enabled = True
    original_providers = settings.byok_allowed_providers
    settings.byok_allowed_providers = ("groq",)
    assert client.post("/customer/providers", headers=ORIGIN, json=payload).status_code == 403
    settings.byok_allowed_providers = original_providers
    assert (
        client.post(
            "/customer/providers", headers=ORIGIN, json={**payload, "display_name": " "}
        ).status_code
        == 400
    )
    connection = client.post("/customer/providers", headers=ORIGIN, json=payload).json()
    path = f"/customer/providers/{connection['id']}"
    assert client.post("/customer/providers", headers=ORIGIN, json=payload).status_code == 409
    settings.byok_max_connections = 1
    assert (
        client.post(
            "/customer/providers", headers=ORIGIN, json={**payload, "display_name": "Second"}
        ).status_code
        == 409
    )
    assert client.patch(path, headers=ORIGIN, json={"enabled": False}).status_code == 200
    assert client.post(path + "/verify", headers=ORIGIN).status_code == 409
    assert client.patch(path, headers=ORIGIN, json={"enabled": True}).status_code == 200
    settings.byok_allowed_providers = ("groq",)
    assert client.post(path + "/verify", headers=ORIGIN).status_code == 403
    settings.byok_allowed_providers = original_providers
    assert client.post(path + "/verify", headers=ORIGIN).status_code == 200
    assert (
        client.put(
            "/customer/settings", headers=ORIGIN, json={"allowed_models": ["unconfigured-model"]}
        ).status_code
        == 400
    )
    assert (
        client.put(
            "/customer/settings",
            headers=ORIGIN,
            json={"allowed_models": [], "rpm_limit": settings.byok_max_rpm + 1},
        ).status_code
        == 400
    )
    assert client.get("/customer/timeseries").status_code == 200
    assert client.get("/customer/distribution").status_code == 200
    key = client.post("/customer/keys", headers=ORIGIN, json={"name": "App"}).json()["key"]
    settings.byok_max_api_keys = 1
    assert client.post("/customer/keys", headers=ORIGIN, json={"name": "Second"}).status_code == 409
    assert client.get("/customer/keys").status_code == 200
    assert client.post(f"/customer/keys/{uuid4()}/revoke", headers=ORIGIN).status_code == 404
    headers = {"Authorization": "Bearer " + key}
    settings.byok_enabled = False
    assert client.get("/v1/models", headers=headers).status_code == 401
    settings.byok_enabled = True
    settings.byok_allowed_models = ("gemini-flash",)
    assert (
        client.put(
            "/customer/settings", headers=ORIGIN, json={"allowed_models": ["gemini-flash"]}
        ).status_code
        == 200
    )
    assert client.get("/v1/models", headers=headers).status_code == 200
    chat = {
        "model": "gemini-flash",
        "messages": [{"role": "user", "content": "hello"}],
        "stream": True,
    }
    settings.byok_playground_enabled = False
    assert (
        client.post(
            "/customer/playground", headers=ORIGIN, json={"confirmed": True, "chat": chat}
        ).status_code
        == 403
    )
    settings.byok_playground_enabled = True
    assert (
        client.post(
            "/customer/playground", headers=ORIGIN, json={"confirmed": True, "chat": chat}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/customer/cache/invalidate", headers=ORIGIN, json={"scope": "global"}
        ).status_code
        == 400
    )
    with patch("app.services.byok_gateway.scoped_gateway", new=AsyncMock(side_effect=TimeoutError)):
        assert client.post("/v1/chat/completions", headers=headers, json=chat).status_code == 504
    with patch.object(state.redis, "call", new=AsyncMock(return_value=None)):
        assert client.post("/v1/chat/completions", headers=headers, json=chat).status_code == 503
    lease_command = state.redis.lease_command

    async def failed_release(command: str, *args: str | int) -> int | None:
        if command == "ZREM":
            raise RuntimeError("release failed")
        return cast(int | None, await lease_command(command, *args))

    with patch.object(state.redis, "lease_command", new=failed_release):
        assert client.post("/v1/chat/completions", headers=headers, json=chat).status_code == 200

    async def legacy_settings() -> None:
        async with state.database.sessions.begin() as db:
            await db.execute(
                update(Tenant)
                .where(Tenant.id == tenant_id)
                .values(
                    cache_mode="semantic",
                    routing_mode="shadow",
                    cascade_mode="shadow",
                    freshness_policy="off",
                    allow_self_service_invalidation=False,
                )
            )
            prefix, raw = generate_key()
            db.add(
                APIKey(
                    tenant_id=tenant_id,
                    name="Internal",
                    is_internal=True,
                    key_prefix=prefix,
                    key_hash=hash_key(raw, settings.key_hash_secret.get_secret_value()),
                    status="revoked",
                )
            )

    client.portal.call(legacy_settings)
    assert client.get("/customer/settings").json()["cache_mode"] == "semantic"
    assert client.get("/customer/cache/status").json()["embedding_available"] is False
    assert client.get("/v1/models", headers=headers).status_code == 200
    settings.cache_embedder = "sentence-transformers"
    try:
        assert client.get("/v1/models", headers=headers).status_code == 200
    finally:
        settings.cache_embedder = "fake"
    assert (
        client.post(
            "/customer/cache/invalidate", headers=ORIGIN, json={"scope": "tenant"}
        ).status_code
        == 403
    )
    stale = CustomerPrincipal(
        principal.user_id,
        uuid4(),
        principal.session_id,
        principal.email,
        principal.full_name,
        principal.workspace_name,
    )
    app.dependency_overrides[customer_user] = lambda: stale
    try:
        assert client.get("/customer/models").status_code == 404
        assert client.get("/customer/cache/status").status_code == 404
        assert client.get("/customer/settings").status_code == 404
        assert (
            client.put(
                "/customer/settings", headers=ORIGIN, json={"allowed_models": []}
            ).status_code
            == 404
        )
        assert client.post("/customer/providers", headers=ORIGIN, json=payload).status_code == 403
        assert (
            client.post("/customer/keys", headers=ORIGIN, json={"name": "Key"}).status_code == 403
        )
        assert (
            client.post(
                "/customer/playground", headers=ORIGIN, json={"confirmed": True, "chat": chat}
            ).status_code
            == 403
        )
        assert (
            client.patch(
                "/auth/customer/profile",
                headers=ORIGIN,
                json={"full_name": "Name", "workspace_name": "Name"},
            ).status_code
            == 404
        )
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize(
    "options, message",
    [
        ({"byok_mock_enabled": True}, "Mock BYOK"),
        ({"customer_email_directory": Path("test-mail")}, "Development email"),
        ({"customer_registration_enabled": True}, "requires SMTP"),
        (
            {
                "customer_registration_enabled": True,
                "customer_smtp_host": "smtp.example.invalid",
                "customer_origin": "https://example.invalid",
            },
            "requires BYOK",
        ),
    ],
)
def test_production_customer_configuration(options: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Settings.model_validate(
            {
                "app_env": "production",
                "admin_token": "strong-admin-secret-0123456789-AbCdEf",
                "key_hash_secret": "strong-hash-secret-0123456789-GhIjKl",
                "database_url": "postgresql+asyncpg://test:fixture@localhost/test",
                **options,
            }
        )


PASSWORD = "customer-password-123"
ORIGIN = {"Origin": "http://localhost:3100"}


@pytest.fixture
def customer_client(
    settings: Settings, tmp_path: Path, request: pytest.FixtureRequest
) -> Iterator[TestClient]:
    settings.customer_registration_enabled = True
    settings.customer_email_directory = tmp_path
    settings.byok_enabled = True
    settings.byok_mock_enabled = True
    settings.cache_command_timeout = 0.5
    settings.redis_command_timeout = 2
    settings.redis_connect_timeout = 2
    settings.cache_lookup_timeout_ms = 2000
    settings.byok_encryption_keys = SecretStr(
        json.dumps({"1": base64.b64encode(secrets.token_bytes(32)).decode()})
    )
    settings.redis_prefix += ":customer-test:" + uuid4().hex
    if getattr(request, "param", None) == "semantic":
        settings.byok_mock_enabled = False
        settings.cache_generation_refresh_seconds = 60
        settings.cache_semantic_max_wait_ms = 1000
        settings.cache_semantic_vector_timeout_ms = 1000
        if model_path := os.getenv("PHASE141_LOCAL_MODEL_PATH"):
            settings.cache_embedder = "sentence-transformers"
            settings.cache_model_path = Path(model_path)
            settings.cache_embedding_workers = 1
            settings.cache_embedding_intraop_threads = 2
    if getattr(request, "param", None) in ("real", "semantic"):
        settings.models_path = (
            Path(__file__).resolve().parents[2] / "examples/models.byok-real.yaml"
        )
    if getattr(request, "param", None) == "demo":
        settings.models_path = (
            Path(__file__).resolve().parents[2] / "examples/models.byok-demo.yaml"
        )
    with TestClient(create_app(settings)) as client:
        yield client


def register(client: TestClient, email: str) -> Response:
    return cast(
        Response,
        client.post(
            "/auth/customer/register",
            headers=ORIGIN,
            json={
                "email": email,
                "password": PASSWORD,
                "confirm_password": PASSWORD,
                "full_name": "Customer",
                "workspace_name": "Workspace",
            },
        ),
    )


def latest_token(directory: Path) -> str:
    file = max(directory.glob("*.eml"), key=lambda item: item.stat().st_mtime_ns)
    return file.read_text().split("Your single-use token is ")[1].strip()


def login(client: TestClient, email: str, password: str = PASSWORD) -> Response:
    return cast(
        Response,
        client.post(
            "/auth/customer/login",
            headers=ORIGIN,
            json={
                "email": email,
                "password": password,
            },
        ),
    )


def test_registration_and_session(customer_client: TestClient, tmp_path: Path) -> None:
    client = customer_client
    assert register(client, "  A@Example.com ").status_code == 202
    assert register(client, "a@example.com").status_code == 202
    assert len(list(tmp_path.glob("*.eml"))) == 1
    assert login(client, "a@example.com").status_code == 401
    token = latest_token(tmp_path)
    assert (
        client.post(
            "/auth/customer/verify-email", headers=ORIGIN, json={"token": token}
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/auth/customer/verify-email", headers=ORIGIN, json={"token": token}
        ).status_code
        == 401
    )
    result = login(client, "a@example.com")
    assert result.status_code == 200
    assert "HttpOnly" in result.headers["set-cookie"]
    assert "token" not in result.json()
    first = client.get("/auth/customer/me").json()
    assert first["email"] == "a@example.com"
    assert client.get("/admin/tenants").status_code == 401
    assert client.post("/auth/customer/logout").status_code == 403
    assert client.post("/auth/customer/logout", headers=ORIGIN).status_code == 200
    assert client.get("/auth/customer/me").status_code == 401
    assert register(client, "b@example.com").status_code == 202
    assert (
        client.post(
            "/auth/customer/verify-email",
            headers=ORIGIN,
            json={
                "token": latest_token(tmp_path),
            },
        ).status_code
        == 200
    )
    assert login(client, "b@example.com").status_code == 200
    assert client.get("/auth/customer/me").json()["tenant_id"] != first["tenant_id"]


def test_reset_revokes_session(customer_client: TestClient, tmp_path: Path) -> None:
    client = customer_client
    email = "reset@example.com"
    assert register(client, email).status_code == 202
    assert (
        client.post(
            "/auth/customer/verify-email",
            headers=ORIGIN,
            json={
                "token": latest_token(tmp_path),
            },
        ).status_code
        == 200
    )
    assert login(client, email).status_code == 200
    assert (
        client.post(
            "/auth/customer/forgot-password", headers=ORIGIN, json={"email": email}
        ).status_code
        == 202
    )
    data = {"token": latest_token(tmp_path), "password": "new-password-123"}
    assert (
        client.post("/auth/customer/reset-password", headers=ORIGIN, json=data).status_code == 200
    )
    assert (
        client.post("/auth/customer/reset-password", headers=ORIGIN, json=data).status_code == 401
    )
    assert client.get("/auth/customer/me").status_code == 401
    assert login(client, email, "new-password-123").status_code == 200


def test_concurrent_registration(customer_client: TestClient, tmp_path: Path) -> None:
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda email: register(customer_client, email),
                ["race@example.com", "RACE@example.com"],
            )
        )
    assert all(response.status_code == 202 for response in results)
    assert len(list(tmp_path.glob("*.eml"))) == 1


def test_expired_tokens_and_session(customer_client: TestClient, tmp_path: Path) -> None:
    client = customer_client
    assert (
        client.post(
            "/auth/customer/register",
            headers=ORIGIN,
            json={
                "email": "invalid",
                "password": "short",
                "confirm_password": "different",
                "full_name": " ",
                "workspace_name": " ",
            },
        ).status_code
        == 400
    )
    email = "expired@example.com"
    assert register(client, email).status_code == 202
    assert (
        client.post(
            "/auth/customer/verify-email", headers=ORIGIN, json={"token": latest_token(tmp_path)}
        ).status_code
        == 200
    )
    assert login(client, email).status_code == 200
    assert (
        client.post(
            "/auth/customer/forgot-password", headers=ORIGIN, json={"email": email}
        ).status_code
        == 202
    )
    assert client.portal is not None

    async def expire() -> None:
        sessions = cast(FastAPI, client.app).state.database.sessions
        async with sessions.begin() as db:
            past = datetime.now(UTC) - timedelta(seconds=1)
            await db.execute(update(CustomerSession).values(expires_at=past))
            await db.execute(update(CustomerActionToken).values(expires_at=past))

    client.portal.call(expire)
    assert client.get("/auth/customer/me").status_code == 401
    assert (
        client.post(
            "/auth/customer/reset-password",
            headers=ORIGIN,
            json={"token": latest_token(tmp_path), "password": "new-password-123"},
        ).status_code
        == 401
    )
    assert login(client, email).status_code == 200
    assert (
        client.post(
            "/auth/customer/change-password",
            headers=ORIGIN,
            json={
                "current_password": PASSWORD,
                "new_password": "new-password-123",
            },
        ).status_code
        == 200
    )
    assert client.get("/auth/customer/me").status_code == 401


def test_two_customer_byok_workspaces(
    customer_client: TestClient, tmp_path: Path, settings: Settings
) -> None:
    client = customer_client
    keys = []
    connections = []
    customer_ids = []
    request_ids = []
    assert client.portal is not None
    writer = cast(FastAPI, client.app).state.usage_logger
    for email, provider, model in (
        ("first@example.com", "gemini", "gemini-flash"),
        ("second@example.com", "groq", "llama-3.3-70b"),
    ):
        assert register(client, email).status_code == 202
        assert (
            client.post(
                "/auth/customer/verify-email",
                headers=ORIGIN,
                json={
                    "token": latest_token(tmp_path),
                },
            ).status_code
            == 200
        )
        assert login(client, email).status_code == 200
        customer_ids.append(client.get("/auth/customer/me").json()["user_id"])
        secret = "mock-test-credential-" + provider
        response = client.post(
            "/customer/providers",
            headers=ORIGIN,
            json={
                "provider": provider,
                "display_name": provider,
                "api_key": secret,
            },
        )
        assert response.status_code == 201, response.text
        assert secret not in response.text
        connection = response.json()["id"]
        connections.append(connection)
        response = client.post(f"/customer/providers/{connection}/verify", headers=ORIGIN)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "mock_verified"
        assert (
            client.put(
                "/customer/settings",
                headers=ORIGIN,
                json={
                    "allowed_models": [model],
                    "cache_mode": "exact",
                },
            ).status_code
            == 200
        )
        response = client.post("/customer/keys", headers=ORIGIN, json={"name": "application"})
        assert response.status_code == 201, response.text
        key = response.json()
        keys.append(key)
        bearer = {"Authorization": "Bearer " + key["key"]}
        response = client.get("/v1/models", headers=bearer)
        assert response.status_code == 200, response.text
        assert [entry["id"] for entry in response.json()["data"]] == [model]
        response = client.post(
            "/v1/chat/completions",
            headers=bearer,
            json={
                "model": model,
                "messages": [{"role": "user", "content": "Hello"}],
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["X-Gateway-Provider"] == provider
        request_ids.append(response.headers["X-Gateway-Request-ID"])
        client.portal.call(writer.flush)
        history = client.get("/customer/requests")
        assert history.status_code == 200
        assert all(row["tenant_id"] == key["tenant_id"] for row in history.json()["data"])
        assert client.get(f"/customer/requests/{request_ids[-1]}").status_code == 200
        assert client.get("/customer/settings").status_code == 200
        response = client.post(
            "/customer/playground",
            headers=ORIGIN,
            json={
                "confirmed": True,
                "chat": {"model": model, "messages": [{"role": "user", "content": "Playground"}]},
            },
        )
        assert response.status_code == 200, response.text
        assert response.headers["X-Gateway-Provider"] == provider
    assert (
        client.patch(
            f"/customer/providers/{connections[0]}",
            headers=ORIGIN,
            json={
                "enabled": False,
            },
        ).status_code
        == 404
    )
    assert client.post(f"/customer/keys/{keys[0]['id']}/revoke", headers=ORIGIN).status_code == 404
    assert client.get(f"/customer/requests/{request_ids[0]}").status_code == 404
    assert client.get("/customer/overview").status_code == 200
    assert client.get("/customer/savings").status_code == 200
    assert (
        client.post(
            "/customer/cache/invalidate", headers=ORIGIN, json={"scope": "tenant", "reason": "test"}
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/customer/providers/{connections[1]}",
            headers=ORIGIN,
            json={
                "enabled": False,
            },
        ).status_code
        == 200
    )
    assert (
        client.get("/v1/models", headers={"Authorization": "Bearer " + keys[1]["key"]}).json()[
            "data"
        ]
        == []
    )
    admin = {"Authorization": "Bearer " + settings.admin_token.get_secret_value()}
    assert client.get("/admin/customers/summary", headers=admin).json()["registered"] == 2
    assert (
        client.get("/admin/customers", headers=admin, params={"search": "second"}).json()["total"]
        == 1
    )
    assert (
        client.get(f"/admin/customers/{keys[1]['tenant_id']}/providers", headers=admin).status_code
        == 200
    )
    assert (
        client.post(
            f"/admin/customers/{keys[1]['tenant_id']}/providers/{connections[1]}/disable",
            headers=admin,
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/customer/providers/{connections[1]}", headers=ORIGIN, json={"enabled": True}
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/admin/customers/{customer_ids[1]}/status",
            headers=admin,
            json={
                "status": "suspended",
            },
        ).status_code
        == 200
    )
    assert client.get("/auth/customer/me").status_code == 401
    assert (
        client.get("/v1/models", headers={"Authorization": "Bearer " + keys[1]["key"]}).status_code
        == 403
    )
    assert (
        client.patch(
            f"/admin/customers/{customer_ids[1]}/status",
            headers=admin,
            json={
                "status": "active",
            },
        ).status_code
        == 200
    )
    assert login(client, "second@example.com").status_code == 200
    assert client.post(f"/customer/keys/{keys[1]['id']}/revoke", headers=ORIGIN).status_code == 200
    assert (
        client.get("/v1/models", headers={"Authorization": "Bearer " + keys[1]["key"]}).status_code
        == 401
    )
    assert client.delete(f"/customer/providers/{connections[1]}", headers=ORIGIN).status_code == 204
    assert (
        client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer " + TEST_KEY},
            json={
                "model": "mock-echo",
                "messages": [{"role": "user", "content": "Legacy tenant"}],
            },
        ).status_code
        == 200
    )


def test_account_profile_sessions_and_deletion(
    customer_client: TestClient, tmp_path: Path, settings: Settings
) -> None:
    client = customer_client
    email = "settings@example.com"
    assert register(client, email).status_code == 202
    assert (
        client.post(
            "/auth/customer/verify-email",
            headers=ORIGIN,
            json={
                "token": latest_token(tmp_path),
            },
        ).status_code
        == 200
    )
    assert login(client, email).status_code == 200
    first = client.get("/auth/customer/me").json()
    assert login(client, email).status_code == 200
    sessions = client.get("/auth/customer/sessions").json()
    assert len(sessions) == 2
    assert (
        client.delete(f"/auth/customer/sessions/{first['session_id']}", headers=ORIGIN).status_code
        == 200
    )
    assert (
        client.patch(
            "/auth/customer/profile",
            headers=ORIGIN,
            json={
                "full_name": "Updated name",
                "workspace_name": "Updated workspace",
            },
        ).status_code
        == 200
    )
    assert client.get("/auth/customer/me").json()["workspace_name"] == "Updated workspace"
    assert (
        client.post(
            "/customer/providers",
            headers=ORIGIN,
            json={
                "provider": "groq",
                "display_name": "Delete me",
                "api_key": "mock-key-for-deletion",
            },
        ).status_code
        == 201
    )
    key = client.post("/customer/keys", headers=ORIGIN, json={"name": "Delete me"}).json()["key"]
    assert client.get("/customer/providers").status_code == 200
    assert (
        client.post(
            "/auth/customer/deletion-request",
            headers=ORIGIN,
            json={
                "password": PASSWORD,
                "confirmation": "DELETE MY WORKSPACE",
            },
        ).status_code
        == 200
    )
    assert client.get("/auth/customer/me").status_code == 401
    assert client.get("/v1/models", headers={"Authorization": "Bearer " + key}).status_code == 401
    admin = {"Authorization": "Bearer " + settings.admin_token.get_secret_value()}
    assert (
        client.get(f"/admin/customers/{first['tenant_id']}/providers", headers=admin).json() == []
    )


def test_mocked_http_credentials_are_tenant_scoped(
    customer_client: TestClient,
    tmp_path: Path,
    settings: Settings,
) -> None:
    settings.byok_mock_enabled = False
    client = customer_client
    credentials = {
        "Bearer provider-key-for-first": "first answer",
        "Bearer provider-key-for-second": "second answer",
    }
    observed: list[str] = []

    def complete(request: Request) -> Response:
        authorization = request.headers["Authorization"]
        observed.append(authorization)
        return Response(
            200,
            json={
                "id": "mocked-chat",
                "model": "gemini-2.5-flash",
                "choices": [
                    {
                        "message": {"role": "assistant", "content": credentials[authorization]},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
            },
        )

    with respx.mock(assert_all_called=True, assert_all_mocked=True) as mocked:
        mocked.get(settings.gemini_base_url + "/models").mock(
            return_value=Response(200, json={"data": [{"id": "gemini-2.5-flash"}]})
        )
        mocked.post(settings.gemini_base_url + "/chat/completions").mock(side_effect=complete)
        for name in ("first", "second"):
            email = name + "@mocked.example.com"
            assert register(client, email).status_code == 202
            assert (
                client.post(
                    "/auth/customer/verify-email",
                    headers=ORIGIN,
                    json={"token": latest_token(tmp_path)},
                ).status_code
                == 200
            )
            assert login(client, email).status_code == 200
            connection = client.post(
                "/customer/providers",
                headers=ORIGIN,
                json={
                    "provider": "gemini",
                    "display_name": "Private",
                    "api_key": f"provider-key-for-{name}",
                },
            ).json()
            assert (
                client.post(
                    f"/customer/providers/{connection['id']}/verify", headers=ORIGIN
                ).json()["status"]
                == "verified"
            )
            assert (
                client.put(
                    "/customer/settings",
                    headers=ORIGIN,
                    json={
                        "allowed_models": ["gemini-flash"],
                        "cache_mode": "exact",
                    },
                ).status_code
                == 200
            )
            key = client.post("/customer/keys", headers=ORIGIN, json={"name": "App"}).json()["key"]
            bearer = {"Authorization": "Bearer " + key}
            chat = {
                "model": "gemini-flash",
                "messages": [{"role": "user", "content": "Identical prompt"}],
                "temperature": 0,
            }
            response = client.post("/v1/chat/completions", headers=bearer, json=chat)
            assert response.status_code == 200, response.text
            assert response.json()["choices"][0]["message"]["content"] == f"{name} answer"
            assert client.portal is not None
            client.portal.call(cast(FastAPI, client.app).state.cache.flush)
            cached = client.post("/v1/chat/completions", headers=bearer, json=chat)
            assert cached.status_code == 200, cached.text
            assert cached.headers["X-Gateway-Cache"] == "hit-exact"
            assert cached.json()["choices"][0]["message"]["content"] == f"{name} answer"
            assert cached.headers["X-Gateway-Attempts"] == "0"
            client.portal.call(cast(FastAPI, client.app).state.usage_logger.flush)
            created = client.get(
                f"/customer/requests/{response.headers['X-Gateway-Request-ID']}"
            ).json()
            assert created["cache_lookup_reason"] == "not_found"
            assert created["cache_write_status"] == "exact_stored"
            hit = client.get(f"/customer/requests/{cached.headers['X-Gateway-Request-ID']}").json()
            assert Decimal(hit["cost"]) == 0
            assert hit["prompt_tokens"] == hit["completion_tokens"] == 0
        assert observed == list(credentials)
        credentials["Bearer provider-key-rotated"] = "rotated answer"
        assert (
            client.patch(
                f"/customer/providers/{connection['id']}",
                headers=ORIGIN,
                json={
                    "api_key": "provider-key-rotated",
                },
            ).status_code
            == 200
        )
        assert client.get("/v1/models", headers=bearer).json()["data"] == []
        assert (
            client.post(
                f"/customer/providers/{connection['id']}/verify", headers=ORIGIN
            ).status_code
            == 200
        )
        rotated = client.post("/v1/chat/completions", headers=bearer, json=chat)
        assert rotated.status_code == 200, rotated.text
        assert rotated.json()["choices"][0]["message"]["content"] == "rotated answer"
        assert observed[-1] == "Bearer provider-key-rotated"


def test_connection_verification_errors(
    customer_client: TestClient,
    tmp_path: Path,
    settings: Settings,
    capfd: pytest.CaptureFixture[str],
) -> None:
    client = customer_client
    settings.byok_mock_enabled = False
    email = "verification@example.com"
    assert register(client, email).status_code == 202
    assert (
        client.post(
            "/auth/customer/verify-email",
            headers=ORIGIN,
            json={
                "token": latest_token(tmp_path),
            },
        ).status_code
        == 200
    )
    assert login(client, email).status_code == 200
    secret = "provider-key-for-verification"
    payload = {"provider": "openai", "display_name": "OpenAI", "api_key": secret}
    assert (
        client.post(
            "/customer/providers",
            headers=ORIGIN,
            json={
                **payload,
                "base_url": "http://127.0.0.1/private",
            },
        ).status_code
        == 400
    )
    conn = client.post("/customer/providers", headers=ORIGIN, json=payload).json()
    assert client.portal is not None

    async def check_storage() -> None:
        async with cast(FastAPI, client.app).state.database.sessions() as db:
            row = await db.scalar(
                select(ProviderConnection).where(ProviderConnection.id == UUID(conn["id"]))
            )
            assert row is not None
            assert secret not in row.encrypted_key
            assert (
                CredentialEncryption.from_settings(settings).decrypt(
                    row.encrypted_key, row.tenant_id, row.id, row.provider, row.key_version
                )
                == secret
            )
            assert row.key_version == settings.byok_key_version

    client.portal.call(check_storage)
    with respx.mock(assert_all_mocked=True) as mocked:
        route = mocked.get(settings.openai_base_url + "/models")
        for status, code in (
            (401, "invalid_credentials"),
            (400, "provider_rejected_request"),
            (429, "rate_limited"),
            (503, "provider_unavailable"),
        ):
            route.mock(return_value=Response(status, json={"error": secret}))
            response = client.post(f"/customer/providers/{conn['id']}/verify", headers=ORIGIN)
            assert response.status_code == 200
            assert response.json()["verification_error"] == code
            assert secret not in response.text
        route.mock(return_value=Response(200, json={"data": {"id": "invalid"}}))
        with patch("app.services.customer_auth.CustomerAuth.throttle", new=AsyncMock()):
            response = client.post(f"/customer/providers/{conn['id']}/verify", headers=ORIGIN)
        assert response.json()["verification_error"] == "verification_unavailable"
        route.mock(return_value=Response(200, json={"data": [{"id": "unsupported-model"}]}))
        response = client.post(f"/customer/providers/{conn['id']}/verify", headers=ORIGIN)
        assert response.json()["status"] == "verified"
        assert response.json()["discovered_models"] == []
        assert response.json()["verification_error"] == "no_compatible_models"
        assert secret not in capfd.readouterr().err


@pytest.mark.parametrize("customer_client", ["demo"], indirect=True)
def test_mock_demo_fallback_and_cascade(
    customer_client: TestClient, tmp_path: Path, settings: Settings
) -> None:
    client = customer_client
    email = "demo@example.com"
    assert register(client, email).status_code == 202
    assert (
        client.post(
            "/auth/customer/verify-email",
            headers=ORIGIN,
            json={
                "token": latest_token(tmp_path),
            },
        ).status_code
        == 200
    )
    assert login(client, email).status_code == 200
    for provider in ("gemini", "groq", "openai"):
        response = client.post(
            "/customer/providers",
            headers=ORIGIN,
            json={
                "provider": provider,
                "display_name": provider,
                "api_key": f"mock-credential-{provider}",
            },
        )
        assert response.status_code == 201, response.text
        identity = response.json()["id"]
        assert (
            client.post(f"/customer/providers/{identity}/verify", headers=ORIGIN).json()["status"]
            == "mock_verified"
        )
    assert (
        client.put(
            "/customer/settings",
            headers=ORIGIN,
            json={
                "allowed_models": ["demo-gemini", "demo-groq", "demo-openai", "demo-fallback"],
                "routing_mode": "on",
                "cascade_mode": "on",
                "cascade_max_escalations": 2,
            },
        ).status_code
        == 200
    )
    key = client.post("/customer/keys", headers=ORIGIN, json={"name": "Demo"}).json()["key"]
    headers = {"Authorization": "Bearer " + key}
    fallback = client.post(
        "/v1/chat/completions",
        headers=headers,
        json={
            "model": "demo-fallback",
            "messages": [{"role": "user", "content": "Hello"}],
        },
    )
    assert fallback.status_code == 200, fallback.text
    assert fallback.headers["X-Gateway-Fallback-Used"] == "true"
    assert fallback.headers["X-Gateway-Provider"] == "groq"
    auto = client.post(
        "/v1/chat/completions",
        headers=headers,
        json={
            "model": "auto",
            "messages": [{"role": "user", "content": "6 * 7"}],
        },
    )
    assert auto.status_code == 200, auto.text
    assert auto.json()["choices"][0]["message"]["content"] == "42"
    settings.byok_max_concurrent = 1
    settings.mock_latency_ms = 1500

    def send(_: int) -> int:
        response = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "demo-openai",
                "messages": [{"role": "user", "content": "Concurrency"}],
            },
        )
        return int(response.status_code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(send, range(2))) == [200, 429]
    assert (
        client.put(
            "/customer/settings",
            headers=ORIGIN,
            json={
                "allowed_models": ["demo-openai"],
                "monthly_budget": "0.00000001",
                "budget_enforcement": "hard",
            },
        ).status_code
        == 200
    )
    blocked = client.post(
        "/v1/chat/completions",
        headers=headers,
        json={
            "model": "demo-openai",
            "messages": [{"role": "user", "content": "Budget"}],
        },
    )
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "insufficient_quota"


def test_workspace_restrictions_and_keyring_rotation(
    customer_client: TestClient, tmp_path: Path, settings: Settings
) -> None:
    import argparse

    from app.cli import execute

    client = customer_client
    info = verified_customer(client, tmp_path, "restricted@example.com")
    tenant_id = UUID(info["tenant_id"])
    admin = {"Authorization": "Bearer " + settings.admin_token.get_secret_value()}
    path = f"/admin/customers/{tenant_id}/policy"
    missing = f"/admin/customers/{uuid4()}/policy"
    assert client.get(missing, headers=admin).status_code == 404
    assert client.put(missing, headers=admin, json={}).status_code == 404
    assert client.get(path, headers=admin).status_code == 200
    assert client.get("/customer/budget").json()["tenant_id"] == str(tenant_id)
    assert client.get(path).status_code == 401
    payload = {"provider": "gemini", "display_name": "Private", "api_key": "mock-secret-rotation"}
    created = client.post("/customer/providers", headers=ORIGIN, json=payload)
    assert created.status_code == 201
    identity = UUID(created.json()["id"])
    verify = f"/customer/providers/{identity}/verify"
    assert client.post(verify, headers=ORIGIN).status_code == 200
    assert connection_name(RequestView.model_construct(deployment_id=None), {}) is None
    original_get = AsyncSession.get

    async def missing_tenant(self: AsyncSession, entity: Any, ident: Any, **kwargs: Any) -> Any:
        if entity is Tenant:
            return None
        return await original_get(self, entity, ident, **kwargs)

    with patch.object(AsyncSession, "get", new=missing_tenant):
        assert client.post(verify, headers=ORIGIN).status_code == 403
    preferences = {
        "allowed_models": ["gemini-flash"],
        "byok_default_model": "gemini-flash",
        "byok_fallback_models": ["gemini-flash"],
    }
    for name in ("byok_default_model", "byok_fallback_models"):
        invalid = {**preferences, name: "unknown" if name == "byok_default_model" else ["unknown"]}
        assert client.put("/customer/settings", headers=ORIGIN, json=invalid).status_code == 400
    assert client.put("/customer/settings", headers=ORIGIN, json=preferences).status_code == 200
    settings.byok_semantic_serving_enabled = False
    for changes, expected in (
        ({"cache_mode": "semantic", "similarity_threshold": "0.90"}, "platform_limit"),
        ({"cache_mode": "semantic"}, "semantic_disabled"),
        ({"cache_mode": "semantic_shadow"}, "semantic_unavailable"),
    ):
        rejected = client.put("/customer/settings", headers=ORIGIN, json={**preferences, **changes})
        assert rejected.status_code == 400
        assert rejected.json()["error"]["code"] == expected
    assert client.get("/customer/settings").json()["byok_default_model"] == "gemini-flash"
    assert (
        client.put(path, headers=admin, json={"byok_allowed_providers": ["groq"]}).status_code
        == 200
    )
    assert client.post(verify, headers=ORIGIN).status_code == 403
    assert client.post("/customer/providers", headers=ORIGIN, json=payload).status_code == 403
    restriction = {
        "byok_allowed_providers": ["gemini"],
        "byok_allowed_models": ["gemini-flash"],
        "byok_max_rpm": 2,
        "byok_max_tpm": 1000,
        "byok_max_connections": 1,
        "byok_max_api_keys": 1,
        "byok_max_concurrent": 1,
        "cache_max_ttl_seconds": 60,
        "byok_playground_enabled": False,
    }
    assert client.put(path, headers=admin, json=restriction).status_code == 200
    assert client.get(path, headers=admin).json()["byok_max_rpm"] == 2
    assert client.put("/customer/settings", headers=ORIGIN, json=preferences).status_code == 400
    limits = {**preferences, "rpm_limit": 2, "tpm_limit": 1000, "cache_ttl_seconds": 60}
    assert client.put("/customer/settings", headers=ORIGIN, json=limits).status_code == 200
    assert (
        client.post(
            "/customer/providers", headers=ORIGIN, json={**payload, "display_name": "Second"}
        ).status_code
        == 409
    )
    key = client.post("/customer/keys", headers=ORIGIN, json={"name": "First"})
    assert key.status_code == 201
    assert client.post("/customer/keys", headers=ORIGIN, json={"name": "Second"}).status_code == 409
    assert (
        client.post(
            "/customer/playground",
            headers=ORIGIN,
            json={
                "confirmed": True,
                "chat": {
                    "model": "gemini-flash",
                    "messages": [{"role": "user", "content": "Hello"}],
                },
            },
        ).status_code
        == 403
    )
    assert (
        client.get(
            "/v1/models", headers={"Authorization": "Bearer " + key.json()["key"]}
        ).status_code
        == 200
    )
    assert client.portal is not None
    state = cast(FastAPI, client.app).state
    assert settings.byok_encryption_keys is not None
    keyring = json.loads(settings.byok_encryption_keys.get_secret_value())
    keyring["2"] = base64.b64encode(secrets.token_bytes(32)).decode()
    settings.byok_encryption_keys = SecretStr(json.dumps(keyring))
    settings.byok_key_version = 2

    async def rotate() -> None:
        with patch("app.cli.Settings", return_value=settings):
            await execute(argparse.Namespace(command="rotate-provider-credentials"))
        assert (
            await CredentialEncryption.from_settings(settings).rotate_connections(
                state.database.sessions
            )
            == 0
        )
        async with state.database.sessions() as db:
            row = await db.get(ProviderConnection, identity)
            assert row is not None
            assert row.key_version == 2
            assert (
                CredentialEncryption.from_settings(settings).decrypt(
                    row.encrypted_key, row.tenant_id, row.id, row.provider, row.key_version
                )
                == payload["api_key"]
            )

    client.portal.call(rotate)


@pytest.mark.parametrize("customer_client", ["real"], indirect=True)
def test_real_mode_model_discovery_and_demo_reconciliation(
    customer_client: TestClient, tmp_path: Path, settings: Settings
) -> None:
    client = customer_client
    info = verified_customer(client, tmp_path, "real-switch@example.com")
    assert client.portal is not None
    state = cast(FastAPI, client.app).state
    real_registry = state.gateway.models
    state.gateway.models = ModelRegistry.load(
        Path(__file__).resolve().parents[2] / "examples/models.byok-demo.yaml"
    )

    async def stale_demo_selection() -> None:
        async with state.database.sessions.begin() as db:
            await db.execute(
                update(Tenant)
                .where(Tenant.id == UUID(info["tenant_id"]))
                .values(
                    allowed_models=["demo-gemini"],
                    byok_default_model="demo-gemini",
                    byok_fallback_models=["demo-gemini"],
                )
            )

    client.portal.call(stale_demo_selection)
    connections = {}
    for provider in ("groq", "gemini"):
        secret = f"provider-secret-{provider}"
        created = client.post(
            "/customer/providers",
            headers=ORIGIN,
            json={
                "provider": provider,
                "display_name": provider,
                "api_key": secret,
            },
        )
        assert created.status_code == 201
        assert secret not in created.text
        path = "/customer/providers/" + created.json()["id"]
        connections[provider] = path
        assert client.post(path + "/verify", headers=ORIGIN).json()["status"] == "mock_verified"
    assert any(
        model["name"] == "demo-gemini" and model["enabled"]
        for model in client.get("/customer/models").json()
    )
    state.gateway.models = real_registry
    settings.byok_allowed_models = ("gemini-3.8-flash", "groq-gpt-oss-120b")
    settings.byok_mock_enabled = False
    settings.mock_enabled = False
    assert client.get("/customer/models").json() == []
    with respx.mock(assert_all_mocked=True) as mocked:
        groq = mocked.get(settings.groq_base_url + "/models").mock(
            return_value=Response(
                200,
                json={
                    "data": [
                        {"id": "openai/gpt-oss-120b"},
                        {"id": "unsupported"},
                        {"id": "llama-3.3-70b-versatile", "active": False},
                    ],
                },
            )
        )
        gemini = mocked.get(settings.gemini_base_url + "/models").mock(
            return_value=Response(
                200,
                json={
                    "data": [{"id": "models/gemini-3.8-flash"}, {"id": "unsupported"}],
                },
            )
        )
        for provider, route, upstream in (
            ("groq", groq, "openai/gpt-oss-120b"),
            ("gemini", gemini, "gemini-3.8-flash"),
        ):
            verified = client.post(connections[provider] + "/verify", headers=ORIGIN).json()
            assert verified["status"] == "verified"
            assert verified["discovered_models"] == [upstream]
            assert (
                route.calls.last.request.headers["Authorization"]
                == f"Bearer provider-secret-{provider}"
            )
        eligible = client.get("/customer/models").json()
        assert {model["name"] for model in eligible} == set(settings.byok_allowed_models)
        assert all(not model["enabled"] for model in eligible)
        assert (
            client.put(
                "/customer/settings",
                headers=ORIGIN,
                json={
                    "allowed_models": list(settings.byok_allowed_models),
                    "byok_default_model": "gemini-3.8-flash",
                },
            ).status_code
            == 200
        )
        assert all(model["enabled"] for model in client.get("/customer/models").json())
        key = client.post("/customer/keys", headers=ORIGIN, json={"name": "test"}).json()["key"]
        bearer = {"Authorization": "Bearer " + key}
        assert {
            model["id"] for model in client.get("/v1/models", headers=bearer).json()["data"]
        } == set(settings.byok_allowed_models)
        for provider, alias, upstream in (
            ("groq", "groq-gpt-oss-120b", "openai/gpt-oss-120b"),
            ("gemini", "gemini-3.8-flash", "gemini-3.8-flash"),
        ):
            inference = mocked.post(
                getattr(settings, f"{provider}_base_url") + "/chat/completions"
            ).mock(
                return_value=Response(
                    200,
                    json={
                        "id": "test",
                        "model": upstream,
                        "choices": [
                            {
                                "message": {"role": "assistant", "content": "test answer"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                    },
                )
            )
            response = client.post(
                "/customer/playground",
                headers=ORIGIN,
                json={
                    "confirmed": True,
                    "chat": {"model": alias, "messages": [{"role": "user", "content": "hello"}]},
                },
            )
            assert response.status_code == 200, response.text
            assert (
                inference.calls.last.request.headers["Authorization"]
                == f"Bearer provider-secret-{provider}"
            )
            assert json.loads(inference.calls.last.request.content)["model"] == upstream
        assert (
            client.patch(
                connections["groq"], headers=ORIGIN, json={"api_key": "provider-secret-replaced"}
            ).status_code
            == 200
        )
        assert [model["name"] for model in client.get("/customer/models").json()] == [
            "gemini-3.8-flash"
        ]
        assert (
            client.post(connections["groq"] + "/verify", headers=ORIGIN).json()["status"]
            == "verified"
        )
        assert groq.calls.last.request.headers["Authorization"] == "Bearer provider-secret-replaced"
        assert (
            client.patch(connections["gemini"], headers=ORIGIN, json={"enabled": False}).status_code
            == 200
        )
        assert [model["name"] for model in client.get("/customer/models").json()] == [
            "groq-gpt-oss-120b"
        ]
        verified_customer(client, tmp_path, "real-other@example.com")
        assert client.get("/customer/models").json() == []
        assert client.get("/customer/providers").json() == []
        assert client.post(connections["groq"] + "/verify", headers=ORIGIN).status_code == 404


@pytest.mark.parametrize("customer_client", ["real"], indirect=True)
def test_real_playground_auto_stream_and_nonstream(
    customer_client: TestClient, tmp_path: Path, settings: Settings
) -> None:
    client = customer_client
    settings.byok_mock_enabled = False
    settings.mock_enabled = False
    settings.first_chunk_timeout_seconds = 45
    settings.retry_max_attempts_per_target = 1
    settings.health.consecutive_failures = 1
    state = cast(FastAPI, client.app).state
    assert client.portal is not None

    class DelayedStream(httpx.AsyncByteStream):
        def __init__(self, model: str, delay: float) -> None:
            self.model = model
            self.delay = delay

        async def __aiter__(self) -> AsyncIterator[bytes]:
            await asyncio.sleep(self.delay)
            for choices, usage in (
                (
                    [{"delta": {"role": "assistant", "content": "Answer"}, "finish_reason": None}],
                    None,
                ),
                ([{"delta": {}, "finish_reason": "stop"}], None),
                ([], {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4}),
            ):
                payload = {
                    "id": "provider-stream",
                    "model": self.model,
                    "choices": choices,
                    "usage": usage,
                }
                yield f"data: {json.dumps(payload)}\n\n".encode()
            yield b"data: [DONE]\n\n"

    with respx.mock(assert_all_mocked=True) as mocked:
        for provider, alias, upstream in (
            ("gemini", "gemini-3.8-flash", "gemini-3.8-flash"),
            ("groq", "groq-gpt-oss-120b", "openai/gpt-oss-120b"),
        ):
            verified_customer(client, tmp_path, f"runtime-{provider}@example.com")
            secret = f"tenant-runtime-{provider}-secret"
            base = getattr(settings, f"{provider}_base_url")
            mocked.get(base + "/models").mock(
                return_value=Response(200, json={"data": [{"id": upstream}]})
            )
            row = client.post(
                "/customer/providers",
                headers=ORIGIN,
                json={
                    "provider": provider,
                    "display_name": "Runtime",
                    "api_key": secret,
                },
            ).json()
            assert (
                client.post(f"/customer/providers/{row['id']}/verify", headers=ORIGIN).json()[
                    "status"
                ]
                == "verified"
            )
            assert (
                client.put(
                    "/customer/settings",
                    headers=ORIGIN,
                    json={
                        "allowed_models": [alias],
                        "routing_mode": "on",
                        "cascade_mode": "on",
                        # This test deliberately exercises every upstream attempt.
                        "cache_mode": "off",
                    },
                ).status_code
                == 200
            )
            route = mocked.post(base + "/chat/completions")
            route.mock(
                return_value=Response(
                    200,
                    json={
                        "id": "provider-completion",
                        "model": upstream,
                        "choices": [
                            {
                                "message": {"role": "assistant", "content": "Answer"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
                    },
                )
            )
            chat = {
                "model": "auto",
                "messages": [{"role": "user", "content": "hello"}],
                "max_tokens": 256,
                "temperature": 0,
            }
            response = client.post(
                "/customer/playground", headers=ORIGIN, json={"confirmed": True, "chat": chat}
            )
            assert response.status_code == 200, response.text
            assert response.json()["choices"][0]["message"]["content"] == "Answer"
            assert response.headers["X-Gateway-Provider"] == provider
            assert route.calls.last.request.headers["Authorization"] == "Bearer " + secret
            assert json.loads(route.calls.last.request.content)["model"] == upstream
            delay = 10.25 if provider == "gemini" else 0
            route.mock(return_value=Response(200, stream=DelayedStream(upstream, delay)))
            response = client.post(
                "/customer/playground",
                headers=ORIGIN,
                json={"confirmed": True, "chat": {**chat, "stream": True}},
            )
            assert response.status_code == 200, response.text
            assert '"content":"Answer"' in response.text
            assert '"total_tokens":4' in response.text
            assert response.text.endswith("data: [DONE]\n\n")
            assert response.headers["X-Gateway-Provider"] == provider
            payload = json.loads(route.calls.last.request.content)
            assert payload["model"] == upstream and payload["stream"] is True
            assert payload["stream_options"] == {"include_usage": True}
            assert route.calls.last.request.headers["Authorization"] == "Bearer " + secret
            route.mock(return_value=Response(503, json={"error": {"message": secret}}))
            response = client.post(
                "/customer/playground",
                headers=ORIGIN,
                json={"confirmed": True, "chat": {**chat, "stream": True}},
            )
            assert response.status_code == 503, response.text
            assert response.json()["error"]["code"] == "provider_unavailable"
            assert response.headers["X-Gateway-Upstream-Status"] == "503"
            assert secret not in response.text
            request_id = response.headers["X-Gateway-Request-ID"]
            calls = route.call_count
            blocked = client.post(
                "/customer/playground", headers=ORIGIN, json={"confirmed": True, "chat": chat}
            )
            assert blocked.status_code == 503, blocked.text
            assert blocked.json()["error"]["code"] == "provider_circuit_open"
            assert route.call_count == calls
            client.portal.call(state.usage_logger.flush)
            detail = client.get(f"/customer/requests/{request_id}").json()
            assert detail["attempts"][0]["http_status"] == 503
            assert detail["attempts"][0]["error_type"] == "provider_unavailable"


@pytest.mark.parametrize("customer_client", ["real"], indirect=True)
@pytest.mark.parametrize("stream", [False, True])
def test_real_gemini_503_uses_only_enabled_approved_groq_fallback(
    customer_client: TestClient, tmp_path: Path, settings: Settings, stream: bool
) -> None:
    client = customer_client
    settings.byok_mock_enabled = False
    settings.mock_enabled = False
    settings.health.consecutive_failures = 99
    verified_customer(client, tmp_path, "fallback-real@example.com")
    with respx.mock(assert_all_mocked=True) as mocked:
        for provider, upstream in (("gemini", "gemini-3.8-flash"), ("groq", "openai/gpt-oss-120b")):
            base = getattr(settings, f"{provider}_base_url")
            mocked.get(base + "/models").mock(
                return_value=Response(200, json={"data": [{"id": upstream}]})
            )
            created = client.post(
                "/customer/providers",
                headers=ORIGIN,
                json={
                    "provider": provider,
                    "display_name": provider,
                    "api_key": f"tenant-fallback-{provider}-secret",
                },
            )
            assert created.status_code == 201
            assert (
                client.post(
                    f"/customer/providers/{created.json()['id']}/verify", headers=ORIGIN
                ).json()["status"]
                == "verified"
            )
        gemini = mocked.post(settings.gemini_base_url + "/chat/completions").mock(
            return_value=Response(
                503,
                headers={"Retry-After": "90"},
                json={
                    "error": {"status": "UNAVAILABLE", "message": "Model overloaded; private data"}
                },
            )
        )
        upstream = "openai/gpt-oss-120b"
        usage = {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4}
        if stream:
            chunks = [
                {
                    "id": "groq-answer",
                    "model": upstream,
                    "choices": [{"delta": {"content": "4"}, "finish_reason": None}],
                },
                {
                    "id": "groq-answer",
                    "model": upstream,
                    "choices": [{"delta": {}, "finish_reason": "stop"}],
                },
                {"id": "groq-answer", "model": upstream, "choices": [], "usage": usage},
            ]
            groq_response = Response(
                200,
                text="".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks)
                + "data: [DONE]\n\n",
            )
        else:
            groq_response = Response(
                200,
                json={
                    "id": "groq-answer",
                    "model": upstream,
                    "choices": [
                        {"message": {"role": "assistant", "content": "4"}, "finish_reason": "stop"}
                    ],
                    "usage": usage,
                },
            )
        groq = mocked.post(settings.groq_base_url + "/chat/completions").mock(
            return_value=groq_response
        )
        chat = {
            "model": "gemini-3.8-flash",
            "messages": [{"role": "user", "content": "2+2?"}],
            "max_tokens": 256,
            "stream": stream,
            "reasoning_effort": "low",
        }
        # A Groq connection alone does not authorize fallback to any model.
        assert (
            client.put(
                "/customer/settings", headers=ORIGIN, json={"allowed_models": ["gemini-3.8-flash"]}
            ).status_code
            == 200
        )
        blocked = client.post(
            "/customer/playground", headers=ORIGIN, json={"confirmed": True, "chat": chat}
        )
        assert blocked.status_code == 503, blocked.text
        assert gemini.call_count == 1 and groq.call_count == 0
        assert blocked.headers["X-Gateway-Upstream-Retry-After-Seconds"] == "90.0"
        assert blocked.headers["X-Gateway-Upstream-Error-Code"] == "UNAVAILABLE"
        assert "private data" not in blocked.text
        # An explicit empty fallback restriction must also prevent the call.
        enabled = ["gemini-3.8-flash", "groq-gpt-oss-120b"]
        assert (
            client.put(
                "/customer/settings",
                headers=ORIGIN,
                json={"allowed_models": enabled, "byok_fallback_models": []},
            ).status_code
            == 200
        )
        blocked = client.post(
            "/customer/playground", headers=ORIGIN, json={"confirmed": True, "chat": chat}
        )
        assert blocked.status_code == 503 and gemini.call_count == 1 and groq.call_count == 0
        # Configured registry fallback now becomes eligible; Retry-After exceeds
        # the total deadline so the gateway must skip retrying Gemini.
        assert (
            client.put(
                "/customer/settings",
                headers=ORIGIN,
                json={"allowed_models": enabled, "byok_fallback_models": ["groq-gpt-oss-120b"]},
            ).status_code
            == 200
        )
        result = client.post(
            "/customer/playground", headers=ORIGIN, json={"confirmed": True, "chat": chat}
        )
        assert result.status_code == 200, result.text
        assert result.headers["X-Gateway-Provider"] == "groq"
        assert result.headers["X-Gateway-Fallback-Used"] == "true"
        assert result.headers["X-Gateway-Attempts"] == "1"
        assert gemini.call_count == 1 and groq.call_count == 1
        assert (
            groq.calls.last.request.headers["Authorization"] == "Bearer tenant-fallback-groq-secret"
        )
        assert json.loads(groq.calls.last.request.content)["reasoning_effort"] == "low"
        assert (
            gemini.calls.last.request.headers["Authorization"]
            == "Bearer tenant-fallback-gemini-secret"
        )
        assert json.loads(gemini.calls.last.request.content)["reasoning_effort"] == "low"


@pytest.mark.parametrize("customer_client", ["real"], indirect=True)
def test_adaptive_auto_reasoning_and_fallback_cache(
    customer_client: TestClient, tmp_path: Path, settings: Settings
) -> None:
    client = customer_client
    settings.byok_mock_enabled = False
    settings.mock_enabled = False
    verified_customer(client, tmp_path, "phase15-adaptive@example.com")
    state = cast(FastAPI, client.app).state
    assert client.portal is not None
    with respx.mock(assert_all_mocked=True) as mocked:
        for provider, upstream in (("gemini", "gemini-3.8-flash"), ("groq", "openai/gpt-oss-120b")):
            base = getattr(settings, f"{provider}_base_url")
            mocked.get(base + "/models").mock(
                return_value=Response(200, json={"data": [{"id": upstream}]})
            )
            created = client.post(
                "/customer/providers",
                headers=ORIGIN,
                json={
                    "provider": provider,
                    "display_name": provider,
                    "api_key": f"phase15-{provider}-secret",
                },
            )
            assert created.status_code == 201
            assert (
                client.post(
                    f"/customer/providers/{created.json()['id']}/verify", headers=ORIGIN
                ).json()["status"]
                == "verified"
            )
        assert (
            client.put(
                "/customer/settings",
                headers=ORIGIN,
                json={
                    "allowed_models": ["gemini-3.8-flash", "groq-gpt-oss-120b"],
                    "routing_mode": "on",
                    "cache_mode": "exact",
                },
            ).status_code
            == 200
        )
        gemini = mocked.post(settings.gemini_base_url + "/chat/completions").mock(
            return_value=Response(503)
        )
        groq = mocked.post(settings.groq_base_url + "/chat/completions").mock(
            return_value=Response(
                200,
                json={
                    "id": "adaptive",
                    "model": "openai/gpt-oss-120b",
                    "choices": [
                        {"message": {"content": "4", "role": "assistant"}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 1, "total_tokens": 9},
                },
            )
        )
        chat = {
            "model": "auto",
            "messages": [{"role": "user", "content": "What is 2+2?"}],
            "max_tokens": 4096,
            "temperature": 0,
            "reasoning_effort": "auto",
        }

        def submit(body: dict[str, Any]) -> Response:
            return cast(
                Response,
                client.post(
                    "/customer/playground", headers=ORIGIN, json={"confirmed": True, "chat": body}
                ),
            )

        first = submit(chat)
        assert first.status_code == 200, first.text
        assert first.headers["X-Gateway-Fallback-Used"] == "true"
        assert gemini.call_count == groq.call_count == 1
        assert json.loads(groq.calls.last.request.content)["reasoning_effort"] == "low"
        client.portal.call(state.cache.flush)
        client.portal.call(state.usage_logger.flush)
        detail = client.get(f"/customer/requests/{first.headers['X-Gateway-Request-ID']}").json()
        assert detail["execution_diagnostics"]["fallback_cache_rekeyed"] is True
        assert detail["execution_diagnostics"]["desired_tier"] == "small"
        assert detail["cache_write_status"] == "exact_stored"
        second = submit(chat)
        assert second.headers["X-Gateway-Cache"] == "hit-exact", second.text
        assert second.headers["X-Gateway-Attempts"] == "0"
        assert gemini.call_count == groq.call_count == 1
        override = submit({**chat, "reasoning_effort": "high"})
        assert override.headers["X-Gateway-Cache"] == "miss"
        assert gemini.call_count == 1 and groq.call_count == 2
        assert json.loads(groq.calls.last.request.content)["reasoning_effort"] == "high"


@pytest.mark.parametrize("customer_client", ["semantic"], indirect=True)
def test_byok_verified_arithmetic_serving(
    customer_client: TestClient, tmp_path: Path, settings: Settings
) -> None:
    client = customer_client
    state = cast(FastAPI, client.app).state
    assert client.portal is not None
    # CI uses fake vectors; the optional local model exercises real CPU embeddings.
    settings.cache_embedder = "sentence-transformers"
    with respx.mock(assert_all_mocked=True) as mocked:
        mocked.get(settings.groq_base_url + "/models").mock(
            return_value=Response(200, json={"data": [{"id": "openai/gpt-oss-20b"}]})
        )
        upstream = mocked.post(settings.groq_base_url + "/chat/completions").mock(
            return_value=Response(
                200,
                json={
                    "id": "arithmetic",
                    "model": "openai/gpt-oss-20b",
                    "choices": [
                        {"message": {"content": "5", "role": "assistant"}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 1, "total_tokens": 9},
                },
            )
        )

        def workspace(email: str) -> dict[str, str]:
            verified_customer(client, tmp_path, email)
            assert client.get("/customer/settings").json()["cache_mode"] == "exact"
            created = client.post(
                "/customer/providers",
                headers=ORIGIN,
                json={
                    "provider": "groq",
                    "display_name": "Fixture",
                    "api_key": "mock-only-credential",
                },
            )
            assert created.status_code == 201, created.text
            assert (
                client.post(
                    f"/customer/providers/{created.json()['id']}/verify", headers=ORIGIN
                ).json()["status"]
                == "verified"
            )
            updated = client.put(
                "/customer/settings",
                headers=ORIGIN,
                json={
                    "allowed_models": ["groq-gpt-oss-20b"],
                    "routing_mode": "on",
                    "cache_mode": "semantic",
                },
            )
            assert updated.status_code == 200, updated.text
            key = client.post("/customer/keys", headers=ORIGIN, json={"name": "fixture"}).json()[
                "key"
            ]
            return {"Authorization": "Bearer " + key}

        def submit(prompt: str, auth: dict[str, str], stream: bool = False) -> Response:
            return cast(
                Response,
                client.post(
                    "/v1/chat/completions",
                    headers=auth,
                    json={
                        "model": "auto",
                        "reasoning_effort": "auto",
                        "temperature": 0,
                        "messages": [{"role": "user", "content": prompt}],
                        "stream": stream,
                    },
                ),
            )

        auth = workspace("arithmetic-a@example.com")
        first = submit("2+3", auth)
        assert first.status_code == 200 and first.headers["X-Gateway-Cache"] == "miss", first.text
        client.portal.call(state.cache.flush)
        exact = submit("2+3", auth)
        assert exact.headers["X-Gateway-Cache"] == "hit-exact" and upstream.call_count == 1
        hit = submit("What is 2 + 3?", auth)
        assert hit.status_code == 200 and hit.headers["X-Gateway-Cache"] == "hit-semantic", hit.text
        assert hit.headers["X-Gateway-Semantic-Match"] == "verified_arithmetic"
        assert hit.headers["X-Gateway-Attempts"] == "0" and upstream.call_count == 1
        assert hit.json()["choices"][0]["message"]["content"] == "5"
        conversational_wrapper = submit("what is the ans of 2+3", auth)
        assert conversational_wrapper.headers["X-Gateway-Cache"] == "hit-semantic"
        assert (
            conversational_wrapper.headers["X-Gateway-Attempts"] == "0" and upstream.call_count == 1
        )
        streamed = submit("Calculate 2+3", auth, True)
        assert streamed.headers["X-Gateway-Cache"] == "hit-semantic", streamed.text
        assert streamed.headers["X-Gateway-Attempts"] == "0" and upstream.call_count == 1
        assert '"content":"5"' in streamed.text and "data: [DONE]" in streamed.text
        client.portal.call(state.usage_logger.flush)
        detail = client.get(f"/customer/requests/{hit.headers['X-Gateway-Request-ID']}").json()
        assert detail["attempts"] == [] and Decimal(str(detail["cost"])) == 0
        assert detail["prompt_tokens"] == detail["completion_tokens"] == 0
        assert detail["execution_diagnostics"]["semantic_match_method"] == "verified_arithmetic"
        updated = client.put(
            "/customer/settings",
            headers=ORIGIN,
            json={
                "allowed_models": ["groq-gpt-oss-20b"],
                "routing_mode": "on",
                "cache_mode": "semantic_shadow",
            },
        )
        assert updated.status_code == 200, updated.text
        # Seed in the shadow configuration as well, using an uncached expression.
        seed = submit("10-5", auth)
        assert seed.headers["X-Gateway-Cache"] == "miss" and upstream.call_count == 2
        client.portal.call(state.cache.flush)
        shadow = submit("What is 10 - 5?", auth)
        assert shadow.headers["X-Gateway-Cache"] == "miss" and upstream.call_count == 3
        assert shadow.headers["X-Gateway-Semantic-Shadow"] == "would_hit"
        # Switching back is a customer-only operation; previously stored vectors remain reusable.
        restored = client.put(
            "/customer/settings",
            headers=ORIGIN,
            json={
                "allowed_models": ["groq-gpt-oss-20b"],
                "routing_mode": "on",
                "cache_mode": "semantic",
            },
        )
        assert restored.status_code == 200, restored.text
        client.portal.call(state.cache.flush)
        again = submit("Calculate 10-5", auth)
        assert again.headers["X-Gateway-Cache"] == "hit-semantic", again.text
        assert upstream.call_count == 3
        settings.byok_semantic_serving_enabled = False
        retained = client.put(
            "/customer/settings",
            headers=ORIGIN,
            json={"allowed_models": ["groq-gpt-oss-20b"], "routing_mode": "on"},
        )
        assert retained.status_code == 200 and retained.json()["cache_mode"] == "semantic"
        emergency = submit("What is the answer to 10-5?", auth)
        assert emergency.headers["X-Gateway-Cache-Mode"] == "semantic_shadow"
        assert emergency.headers["X-Gateway-Cache"] == "miss" and upstream.call_count == 4
        settings.byok_semantic_serving_enabled = True
        other = workspace("arithmetic-b@example.com")
        isolated = submit("What is 2 + 3?", other)
        assert isolated.headers["X-Gateway-Cache"] == "miss" and upstream.call_count == 5
        client.portal.call(state.cache.flush)
        upstream.mock(
            return_value=Response(
                200,
                json={
                    "id": "different-expression",
                    "model": "openai/gpt-oss-20b",
                    "choices": [
                        {"message": {"content": "6", "role": "assistant"}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 8, "completion_tokens": 1, "total_tokens": 9},
                },
            )
        )
        calls_before = upstream.call_count
        negative = submit("What is 2 + 4?", other)
        assert negative.headers["X-Gateway-Cache"] == "miss"
        assert negative.json()["choices"][0]["message"]["content"] == "6"
        assert upstream.call_count == calls_before + 1
