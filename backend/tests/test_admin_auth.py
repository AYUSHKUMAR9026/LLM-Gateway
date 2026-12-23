import asyncio
from collections.abc import Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar, cast
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import GatewayError
from app.db.models import AdminAuditLog, AdminSession, AdminUser
from app.services.admin_auth import AdminAuth, digest, verify

PASSWORD = "test-password-at-least-twelve"
T = TypeVar("T")


@pytest.fixture(autouse=True)
def login_namespace(settings: Settings) -> None:
    settings.redis_prefix += ":admin-auth-test:" + uuid4().hex


def auth(client: TestClient) -> AdminAuth:
    return cast(AdminAuth, cast(FastAPI, client.app).state.admin_auth)


def run(client: TestClient, coroutine: Coroutine[Any, Any, T]) -> T:
    assert client.portal is not None

    async def execute() -> T:
        return await coroutine

    return client.portal.call(execute)


def seed(client: TestClient) -> None:
    run(client, auth(client).create("Administrator", PASSWORD))


def login(client: TestClient, password: str = PASSWORD, username: str = "administrator") -> str:
    response = client.post("/auth/admin/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return cast(str, response.json()["token"])


def headers(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def test_session_lifecycle_and_static_admin(client: TestClient) -> None:
    assert client.get("/admin/system").status_code == 401
    seed(client)
    token = login(client)
    assert len(token) >= 43
    session_headers = headers(token)
    assert (
        client.get("/auth/admin/me", headers=session_headers).json()["username"] == "administrator"
    )
    assert client.get("/admin/tenants", headers=session_headers).status_code == 200
    system = client.get("/admin/system", headers=session_headers)
    assert system.status_code == 200
    assert system.json() == {"version": client.get("/openapi.json").json()["info"]["version"]}
    settings = cast(FastAPI, client.app).state.settings
    assert (
        client.get(
            "/admin/tenants", headers=headers(settings.admin_token.get_secret_value())
        ).status_code
        == 200
    )
    sessions = client.get("/auth/admin/sessions", headers=session_headers).json()
    assert len(sessions) == 1 and sessions[0]["current"]

    async def stored() -> None:
        async with auth(client).sessions() as db:
            session = await db.scalar(select(AdminSession))
            user = await db.scalar(select(AdminUser))
            assert session is not None and session.token_hash == digest(token)
            assert token not in session.token_hash
            assert user is not None and user.password_hash.startswith("$argon2id$")
            assert await asyncio.to_thread(verify, PASSWORD, user.password_hash)

    run(client, stored())
    assert client.post("/auth/admin/logout", headers=session_headers).status_code == 200
    assert client.get("/auth/admin/me", headers=session_headers).status_code == 401
    assert client.get("/admin/tenants", headers=session_headers).status_code == 401


def test_uniform_failures_and_backoff(client: TestClient) -> None:
    seed(client)
    wrong = {"username": "administrator", "password": "wrong-password"}
    unknown = {"username": "nobody", "password": "wrong-password"}
    first = client.post("/auth/admin/login", json=wrong)
    missing = client.post("/auth/admin/login", json=unknown)
    assert first.status_code == missing.status_code == 401
    assert first.json() == missing.json()
    for _ in range(4):
        assert client.post("/auth/admin/login", json=wrong).status_code == 401
    assert (
        client.post(
            "/auth/admin/login", json={"username": "administrator", "password": PASSWORD}
        ).status_code
        == 401
    )


@pytest.mark.parametrize("field", ["expires_at", "last_used_at"])
def test_session_deadlines(client: TestClient, field: str) -> None:
    seed(client)
    token = login(client)

    async def expire() -> None:
        async with auth(client).sessions.begin() as db:
            await db.execute(
                update(AdminSession).values(**{field: datetime.now(UTC) - timedelta(days=2)})
            )

    run(client, expire())
    assert client.get("/auth/admin/me", headers=headers(token)).status_code == 401


def test_password_change_revokes_every_session(client: TestClient) -> None:
    seed(client)
    first, second = login(client), login(client)
    response = client.post(
        "/auth/admin/change-password",
        headers=headers(first),
        json={
            "current_password": PASSWORD,
            "new_password": "replacement-password-long-enough",
        },
    )
    assert response.status_code == 200
    for token in (first, second):
        assert client.get("/auth/admin/me", headers=headers(token)).status_code == 401
    assert login(client, password="replacement-password-long-enough")


def test_revoke_is_owned_and_admin_actor_cannot_be_spoofed(client: TestClient) -> None:
    seed(client)
    other = run(client, auth(client).create("other", PASSWORD))
    assert other is not None
    first, second = login(client), login(client, username="other")
    own = client.get("/auth/admin/sessions", headers=headers(first)).json()[0]["id"]
    assert client.delete("/auth/admin/sessions/" + own, headers=headers(second)).json() == {
        "success": False
    }
    assert client.delete("/auth/admin/sessions/" + own, headers=headers(first)).json() == {
        "success": True
    }


def test_password_validation_and_hash_errors(client: TestClient) -> None:
    from app.core.errors import GatewayError

    with pytest.raises(GatewayError):
        run(client, auth(client).create("admin", "short"))
    assert not verify("password", "invalid-hash")
    with patch("app.services.admin_auth.verify", return_value=False):
        assert (
            client.post(
                "/auth/admin/login", json={"username": "absent", "password": PASSWORD}
            ).status_code
            == 401
        )


def test_mutations_audit_authenticated_actor_and_never_secrets(client: TestClient) -> None:
    seed(client)
    token = login(client)
    response = client.post(
        "/admin/tenants",
        headers={
            **headers(token),
            "X-Admin-Username": "spoofed",
            "X-Admin-Reason": "integration test",
        },
        json={"slug": "audit-example", "name": "Audited tenant"},
    )
    assert response.status_code == 201

    async def check() -> None:
        async with auth(client).sessions() as db:
            entries = list(await db.scalars(select(AdminAuditLog)))
            assert len(entries) == 1
            entry = entries[0]
            assert entry.actor == "administrator" and entry.actor_type == "session"
            assert entry.action == "POST /admin/tenants" and entry.outcome == "success"
            assert entry.reason == "integration test"
            assert token not in repr(entry.__dict__) and PASSWORD not in repr(entry.__dict__)

    run(client, check())


@pytest.mark.parametrize("counts", [[0], [1, 0]])
def test_login_rate_limit_rejects_ip_and_username_uniformly(
    client: TestClient, counts: list[int]
) -> None:
    with patch.object(auth(client), "redis") as redis:
        redis.call = AsyncMock(side_effect=counts)
        response = client.post(
            "/auth/admin/login", json={"username": "unknown", "password": PASSWORD}
        )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_admin_token"


def test_password_change_fails_closed_on_bad_password_and_removed_user(client: TestClient) -> None:
    seed(client)
    token = login(client)
    principal = run(client, auth(client).authenticate(token))
    with pytest.raises(GatewayError, match="Password must"):
        run(client, auth(client).change_password(principal, PASSWORD, "short"))
    with pytest.raises(GatewayError):
        run(client, auth(client).change_password(principal, "wrong", "new-password-long-enough"))
    # Simulate deletion between verifying the old password and acquiring the update lock.
    with (
        patch.object(AsyncSession, "scalar", new=AsyncMock(return_value=None)),
        pytest.raises(GatewayError),
    ):
        run(client, auth(client).change_password(principal, PASSWORD, "new-password-long-enough"))
