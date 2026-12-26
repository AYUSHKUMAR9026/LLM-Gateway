import base64
import json
import secrets
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import pytest
import respx
from conftest import TEST_KEY
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Request, Response
from pydantic import SecretStr
from sqlalchemy import select, update

from app.core.config import Settings
from app.db.models import CustomerActionToken, CustomerSession, ProviderConnection
from app.main import create_app
from app.services.credential_encryption import CredentialEncryption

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
    settings.cache_lookup_timeout_ms = 2000
    settings.byok_encryption_keys = SecretStr(
        json.dumps({"1": base64.b64encode(secrets.token_bytes(32)).decode()})
    )
    settings.redis_prefix += ":customer-test:" + uuid4().hex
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
            (429, "rate_limited"),
            (503, "provider_unavailable"),
        ):
            route.mock(return_value=Response(status, json={"error": secret}))
            response = client.post(f"/customer/providers/{conn['id']}/verify", headers=ORIGIN)
            assert response.status_code == 200
            assert response.json()["verification_error"] == code
            assert secret not in response.text
        route.mock(return_value=Response(200, json={"data": [{"id": "unsupported-model"}]}))
        response = client.post(f"/customer/providers/{conn['id']}/verify", headers=ORIGIN)
        assert response.json()["status"] == "verified"
        assert response.json()["discovered_models"] == []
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
