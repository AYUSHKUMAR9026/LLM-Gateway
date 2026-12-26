import base64
import json
import secrets
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Request, Response
from pydantic import SecretStr
from sqlalchemy import update

from app.core.config import Settings
from app.db.models import CustomerActionToken, CustomerSession
from app.main import create_app

PASSWORD = "customer-password-123"
ORIGIN = {"Origin": "http://localhost:3100"}


@pytest.fixture
def customer_client(settings: Settings, tmp_path: Path) -> Iterator[TestClient]:
    settings.customer_registration_enabled = True
    settings.customer_email_directory = tmp_path
    settings.byok_enabled = True
    settings.byok_mock_enabled = True
    settings.byok_encryption_keys = SecretStr(
        json.dumps({"1": base64.b64encode(secrets.token_bytes(32)).decode()})
    )
    settings.redis_prefix += ":customer-test:" + uuid4().hex
    with TestClient(create_app(settings)) as client:
        yield client


def register(client: TestClient, email: str) -> Response:
    return client.post(
        "/auth/customer/register",
        headers=ORIGIN,
        json={
            "email": email,
            "password": PASSWORD,
            "confirm_password": PASSWORD,
            "full_name": "Customer",
            "workspace_name": "Workspace",
        },
    )


def latest_token(directory: Path) -> str:
    file = max(directory.glob("*.eml"), key=lambda item: item.stat().st_mtime_ns)
    return file.read_text().split("Your single-use token is ")[1].strip()


def login(client: TestClient, email: str, password: str = PASSWORD) -> Response:
    return client.post(
        "/auth/customer/login",
        headers=ORIGIN,
        json={
            "email": email,
            "password": password,
        },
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
        assert observed == list(credentials)
