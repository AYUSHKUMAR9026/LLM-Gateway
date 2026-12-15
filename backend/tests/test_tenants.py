import argparse
import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.cli import execute
from app.core.auth import AuthContext
from app.core.config import Settings
from app.db.models import APIKey, Tenant
from app.services.auth import model_allowed


def app_of(client: TestClient) -> FastAPI:
    return cast(FastAPI, client.app)


def admin_headers(client: TestClient) -> dict[str, str]:
    return {
        "Authorization": "Bearer " + app_of(client).state.settings.admin_token.get_secret_value()
    }


def create_tenant(client: TestClient, slug: str = "other", **values: Any) -> dict[str, Any]:
    response = client.post(
        "/admin/tenants",
        headers=admin_headers(client),
        json={"name": "Other", "slug": slug, **values},
    )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


def create_key(client: TestClient, tenant_id: str, **values: Any) -> dict[str, Any]:
    response = client.post(
        f"/admin/tenants/{tenant_id}/keys",
        headers=admin_headers(client),
        json={"name": "test", **values},
    )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


def test_admin_crud_and_pagination(client: TestClient) -> None:
    headers = admin_headers(client)
    for value in ({}, {"Authorization": "Bearer wrong"}):
        assert client.get("/admin/tenants", headers=value).status_code == 401
    tenant = create_tenant(client)
    assert client.get(f"/admin/tenants/{tenant['id']}", headers=headers).json() == tenant
    page = client.get("/admin/tenants?limit=1&offset=1", headers=headers).json()
    assert page["total"] == 2 and len(page["data"]) == 1
    assert (
        client.post(
            "/admin/tenants", headers=headers, json={"name": "duplicate", "slug": "other"}
        ).status_code
        == 409
    )
    assert client.get("/admin/tenants?limit=0", headers=headers).status_code == 400
    updated = client.patch(
        f"/admin/tenants/{tenant['id']}",
        headers=headers,
        json={"name": "Renamed", "status": "suspended", "allowed_models": []},
    )
    assert updated.json()["name"] == "Renamed"
    assert updated.json()["allowed_models"] == []
    matches = client.get(
        "/admin/tenants",
        headers=headers,
        params={"search": " RENAMED ", "status": "suspended", "limit": 1},
    ).json()
    assert matches["total"] == 1 and matches["data"] == [updated.json()]
    assert (
        client.get(
            "/admin/tenants", headers=headers, params={"search": "%", "status": "suspended"}
        ).json()["total"]
        == 0
    )
    for path in (f"/admin/tenants/{uuid4()}", f"/admin/tenants/{uuid4()}/keys"):
        assert client.get(path, headers=headers).status_code == 404
    assert (
        client.patch(f"/admin/tenants/{uuid4()}", headers=headers, json={"name": "X"}).status_code
        == 404
    )
    assert (
        client.post(f"/admin/tenants/{uuid4()}/keys", headers=headers, json={}).status_code == 404
    )
    assert client.post(f"/admin/keys/{uuid4()}/revoke", headers=headers).status_code == 404
    for payload in (
        {"name": None},
        {"status": None},
        {"status": "bad"},
        {"allowed_models": ["missing"]},
        {"allowed_models": ["mock-echo", "mock-echo"]},
    ):
        assert (
            client.patch(
                f"/admin/tenants/{tenant['id']}", headers=headers, json=payload
            ).status_code
            == 400
        )


def test_keys_shown_once_and_revoke(client: TestClient) -> None:
    tenant = create_tenant(client)
    key = create_key(client, tenant["id"])
    headers = admin_headers(client)
    listing = client.get(f"/admin/tenants/{tenant['id']}/keys", headers=headers).json()
    assert listing["total"] == 1
    assert "key" not in listing["data"][0] and "key_hash" not in listing["data"][0]
    assert key["key"] not in json.dumps(listing)
    assert "key_hash" not in key
    assert (
        client.post(f"/admin/keys/{key['id']}/revoke", headers=headers).json()["status"]
        == "revoked"
    )
    assert client.post(f"/admin/keys/{key['id']}/revoke", headers=headers).status_code == 200
    assert (
        client.get("/v1/models", headers={"Authorization": "Bearer " + key["key"]}).status_code
        == 401
    )
    for expires in ("2020-01-01T00:00:00Z", "2030-01-01T00:00:00"):
        assert (
            client.post(
                f"/admin/tenants/{tenant['id']}/keys", headers=headers, json={"expires_at": expires}
            ).status_code
            == 400
        )


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("active", 200),
        ("revoked", 401),
        ("expired", 401),
        ("suspended", 403),
        ("unknown", 401),
        ("wrong_secret", 401),
        ("malformed", 401),
    ],
)
def test_auth_matrix(client: TestClient, mode: str, expected: int) -> None:
    tenant = create_tenant(client)
    key = create_key(client, tenant["id"])
    raw = key["key"]
    if mode == "revoked":
        client.post(f"/admin/keys/{key['id']}/revoke", headers=admin_headers(client))
    if mode == "suspended":
        client.patch(
            f"/admin/tenants/{tenant['id']}",
            json={"status": "suspended"},
            headers=admin_headers(client),
        )
    if mode == "expired":

        async def expire() -> None:
            async with app_of(client).state.database.sessions.begin() as session:
                row = await session.get(APIKey, UUID(key["id"]))
                assert row is not None
                row.expires_at = datetime.now(UTC) - timedelta(seconds=1)

        assert client.portal is not None
        client.portal.call(expire)
    if mode == "unknown":
        raw = "lgw_unknown1_" + "a" * 43
    if mode == "wrong_secret":
        raw = raw[:-1] + ("x" if raw[-1] != "x" else "y")
    if mode == "malformed":
        raw = "bad"
    response = client.get("/v1/models", headers={"Authorization": "Bearer " + raw})
    assert response.status_code == expected


def test_isolation(client: TestClient) -> None:
    tenant = create_tenant(client, allowed_models=["gpt-4o-mini"])
    key = create_key(client, tenant["id"])
    headers = {"Authorization": "Bearer " + key["key"]}
    assert [row["id"] for row in client.get("/v1/models", headers=headers).json()["data"]] == [
        "gpt-4o-mini"
    ]
    for model in ("mock-echo", "mock/echo", "mock/echo:timeout"):
        response = client.post(
            "/v1/chat/completions",
            headers=headers,
            json={"model": model, "messages": [{"role": "user", "content": "Hi"}]},
        )
        assert response.status_code == 403
    assert model_allowed(AuthContext(uuid4(), "a", uuid4(), None), "any")
    assert not model_allowed(AuthContext(uuid4(), "b", uuid4(), ()), "mock-echo")


def test_cache_revocation_expiry_and_last_used(client: TestClient) -> None:
    settings = app_of(client).state.settings
    settings.auth_cache_ttl = 0.05
    tenant = create_tenant(client)
    key = create_key(client, tenant["id"])
    headers = {"Authorization": "Bearer " + key["key"]}
    assert client.get("/v1/models", headers=headers).status_code == 200
    assert client.get("/v1/models", headers=headers).status_code == 200
    assert client.portal is not None
    client.portal.call(app_of(client).state.usage_logger.flush)
    listing = client.get(
        f"/admin/tenants/{tenant['id']}/keys", headers=admin_headers(client)
    ).json()
    first = listing["data"][0]["last_used_at"]
    assert first is not None
    client.post(f"/admin/keys/{key['id']}/revoke", headers=admin_headers(client))
    client.portal.call(asyncio.sleep, 0.06)
    assert client.get("/v1/models", headers=headers).status_code == 401
    listing = client.get(
        f"/admin/tenants/{tenant['id']}/keys", headers=admin_headers(client)
    ).json()
    assert listing["data"][0]["last_used_at"] == first


def test_seed_idempotent(client: TestClient, capsys: pytest.CaptureFixture[str]) -> None:
    settings: Settings = app_of(client).state.settings
    assert client.portal is not None
    with patch("app.cli.Settings", return_value=settings):
        client.portal.call(execute, argparse.Namespace(command="seed"))
        first = capsys.readouterr()
        client.portal.call(execute, argparse.Namespace(command="seed"))
        second = capsys.readouterr()
    assert "shown once" in first.err
    a, b = json.loads(first.out), json.loads(second.out)
    assert a["tenant_id"] == b["tenant_id"] and a["key"] != b["key"]
    assert (
        client.get("/v1/models", headers={"Authorization": "Bearer " + a["key"]}).status_code == 200
    )

    async def hashes_only() -> None:
        async with app_of(client).state.database.sessions() as session:
            rows = list(await session.scalars(select(APIKey)))
            assert all(row.key_hash.startswith("lgw_") is False for row in rows)
            assert (
                len(list(await session.scalars(select(Tenant).where(Tenant.slug == "demo")))) == 1
            )

    client.portal.call(hashes_only)
