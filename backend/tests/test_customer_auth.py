from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from httpx import Response

from app.core.config import Settings
from app.main import create_app

PASSWORD = "customer-password-123"
ORIGIN = {"Origin": "http://localhost:3100"}


@pytest.fixture
def customer_client(settings: Settings, tmp_path: Path) -> Iterator[TestClient]:
    settings.customer_registration_enabled = True
    settings.customer_email_directory = tmp_path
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
