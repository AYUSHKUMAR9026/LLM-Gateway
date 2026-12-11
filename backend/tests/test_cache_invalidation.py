import logging
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_cache_http import BODY, enable, flush
from test_tenants import admin_headers, app_of, create_key, create_tenant

from app.core.config import Settings
from app.db.models import CacheEntry


@pytest.fixture(autouse=True)
def controls_io_budget(settings: Settings) -> None:
    settings.redis_command_timeout = 0.5
    settings.redis_connect_timeout = 0.5
    settings.cache_command_timeout = 0.5
    settings.cache_lookup_timeout_ms = 1000
    settings.cache_semantic_vector_timeout_ms = 1000


@pytest.mark.parametrize(
    "scope,target",
    [("tenant", {}), ("model", {"model": "mock-echo"}), ("tag", {"tag": "DOCS"}), ("global", {})],
)
def test_admin_scopes(
    client: TestClient, auth: dict[str, str], scope: str, target: dict[str, Any]
) -> None:
    tenant = enable(client, "exact")
    headers = {**auth, "X-Gateway-Cache-Tags": "docs"}
    assert client.post("/v1/chat/completions", headers=headers, json=BODY).status_code == 200
    flush(client)
    assert (
        client.post("/v1/chat/completions", headers=headers, json=BODY).headers["X-Gateway-Cache"]
        == "hit-exact"
    )
    body = {"tenant_id": None if scope == "global" else tenant, "scope": scope, **target}
    response = client.post("/admin/cache/invalidate", headers=admin_headers(client), json=body)
    assert response.status_code == 200, response.text
    assert response.json()["new_generation"] == 1
    assert response.json()["entries_removed"] is None
    assert (
        client.post("/v1/chat/completions", headers=headers, json=BODY).headers["X-Gateway-Cache"]
        == "miss"
    )
    data = client.get(
        "/admin/cache/generations", headers=admin_headers(client), params={"tenant_id": tenant}
    ).json()["data"]
    assert data[0]["generation"] == 1
    audits = client.get(
        "/admin/cache/invalidations",
        headers=admin_headers(client),
        params={"scope": scope, "actor_type": "admin"},
    ).json()
    assert audits["total"] == 1
    assert audits["data"][0]["id"] == response.json()["audit_id"]


@pytest.mark.parametrize("mode", ["exact", "semantic"])
def test_request_deletes_same_scoped_tagged_key(
    client: TestClient, auth: dict[str, str], mode: str
) -> None:
    state = app_of(client).state
    state.settings.cache_lookup_timeout_ms = 1000
    state.settings.cache_semantic_vector_timeout_ms = 1000
    state.settings.cache_command_timeout = 0.5
    tenant = enable(client, mode, scope="user")
    request = {**BODY, "user": "alice"}
    headers = {**auth, "X-Gateway-Cache-Tags": "docs"}
    assert client.post("/v1/chat/completions", headers=headers, json=request).status_code == 200
    flush(client)
    response = client.post(
        "/admin/cache/invalidate",
        headers={**admin_headers(client), "X-Gateway-Cache-Tags": "DOCS"},
        json={"tenant_id": tenant, "scope": "request", "request": BODY, "scope_user_id": "alice"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["entries_removed"] == 1
    assert response.json()["new_generation"] is None
    assert (
        client.post("/v1/chat/completions", headers=headers, json=request).headers[
            "X-Gateway-Cache"
        ]
        == "miss"
    )
    audits = client.get("/admin/cache/invalidations", headers=admin_headers(client)).json()["data"]
    assert len(audits[0]["target"]) == 64
    assert "hello world" not in str(audits)


def test_tenant_isolation_rate_disabled_and_audit(
    client: TestClient, auth: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    state = app_of(client).state
    state.settings.redis_command_timeout = 0.5
    state.settings.cache_invalidation_rpm = 2
    own = enable(client, "exact")
    other = create_tenant(client)
    other_key = create_key(client, other["id"])
    other_auth = {"Authorization": "Bearer " + other_key["key"]}
    endpoint = "/v1/cache/invalidate"
    assert client.post(endpoint, json={"scope": "tenant"}).status_code == 401
    with (
        caplog.at_level(logging.WARNING, logger="gateway"),
        patch.object(logging.getLogger("gateway"), "propagate", True),
    ):
        assert (
            client.post(
                endpoint,
                headers=auth,
                json={"scope": "tenant", "tenant_id": other["id"], "request": "secret-payload"},
            ).status_code
            == 400
        )
        assert client.post(endpoint, headers=auth, json={"scope": "global"}).status_code == 403
        assert client.post(endpoint, headers=auth, json={"scope": "tenant"}).status_code == 429
    assert "secret-payload" not in caplog.text
    assert (
        len(
            {
                r.__dict__["request_id"]
                for r in caplog.records
                if r.message == "cache_invalidation_rejected"
            }
        )
        == 3
    )
    assert client.post(endpoint, headers=other_auth, json={"scope": "tenant"}).status_code == 200
    assert state.cache.generations.capture(UUID(own), "mock-echo").tenant == 0
    assert state.cache.generations.capture(UUID(other["id"]), "mock-echo").tenant == 1
    assert (
        client.patch(
            f"/admin/tenants/{other['id']}/cache",
            headers=admin_headers(client),
            json={"allow_self_service_invalidation": False},
        ).status_code
        == 200
    )
    assert client.post(endpoint, headers=other_auth, json={"scope": "tenant"}).status_code == 403
    audits = client.get(
        "/admin/cache/invalidations",
        headers=admin_headers(client),
        params={"tenant_id": other["id"]},
    ).json()
    assert audits["total"] == 1 and audits["data"][0]["actor_type"] == "tenant_key"


def test_invalid_targets_purge_and_pagination(client: TestClient, auth: dict[str, str]) -> None:
    tenant = enable(client, "semantic")
    headers = admin_headers(client)
    endpoint = "/admin/cache/invalidate"
    for bad in (
        {"scope": "global", "tenant_id": tenant},
        {"scope": "tenant"},
        {"scope": "model", "tenant_id": tenant},
        {"scope": "tag", "tag": "bad tag", "tenant_id": tenant},
        {"scope": "tenant", "tenant_id": tenant, "reason": "x" * 201},
    ):
        assert client.post(endpoint, headers=headers, json=bad).status_code == 400
    assert (
        client.post(
            endpoint, headers=headers, json={"scope": "tenant", "tenant_id": str(uuid4())}
        ).status_code
        == 404
    )
    assert (
        client.post(
            endpoint,
            headers=headers,
            json={"scope": "model", "tenant_id": tenant, "model": "unknown"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            endpoint,
            headers={**headers, "X-Gateway-Cache-Tags": "bad tag"},
            json={"scope": "request", "tenant_id": tenant, "request": BODY},
        ).status_code
        == 400
    )
    client.post("/v1/chat/completions", headers=auth, json=BODY)
    flush(client)
    state = app_of(client).state
    assert client.portal is not None

    async def old() -> None:
        async with state.database.sessions.begin() as session:
            for row in (await session.scalars(select(CacheEntry))).all():
                from datetime import UTC, datetime

                row.created_at = datetime(2000, 1, 1, tzinfo=UTC)

    client.portal.call(old)
    result = client.post(
        "/admin/cache/purge",
        headers=headers,
        json={
            "tenant_id": tenant,
            "older_than": "2001-01-01T00:00:00Z",
            "model": "mock-echo",
            "limit": 1,
        },
    )
    assert result.status_code == 200, result.text
    assert result.json() == {"entries_removed": 1, "remaining": 0}
    assert (
        client.get(
            "/admin/cache/invalidations",
            headers=headers,
            params={
                "from": "2020-01-01T00:00:00Z",
                "to": "2021-01-01T00:00:00Z",
                "limit": 1,
                "offset": 1,
            },
        ).json()["data"]
        == []
    )
    assert (
        client.get(
            "/admin/cache/invalidations",
            headers=headers,
            params={"from": "2021-01-01T00:00:00Z", "to": "2020-01-01T00:00:00Z"},
        ).status_code
        == 400
    )
    state.settings.redis_command_timeout = 0.5
    with patch.object(state.redis, "script", new=AsyncMock(return_value=None)):
        assert (
            client.post("/v1/cache/invalidate", headers=auth, json={"scope": "tenant"}).status_code
            == 503
        )
