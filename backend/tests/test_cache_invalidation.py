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
@pytest.mark.parametrize("effort", [None, "auto"])
def test_request_deletes_same_scoped_tagged_key(
    client: TestClient, auth: dict[str, str], mode: str, effort: str | None
) -> None:
    state = app_of(client).state
    state.settings.cache_lookup_timeout_ms = 1000
    state.settings.cache_semantic_vector_timeout_ms = 1000
    state.settings.cache_command_timeout = 0.5
    tenant = enable(client, mode, scope="user")
    request = {**BODY, "user": "alice", "reasoning_effort": effort}
    headers = {**auth, "X-Gateway-Cache-Tags": "docs"}
    assert client.post("/v1/chat/completions", headers=headers, json=request).status_code == 200
    flush(client)
    response = client.post(
        "/admin/cache/invalidate",
        headers={**admin_headers(client), "X-Gateway-Cache-Tags": "DOCS"},
        json={
            "tenant_id": tenant,
            "scope": "request",
            "request": {**BODY, "reasoning_effort": effort},
            "scope_user_id": "alice",
        },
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
    caplog.clear()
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
        {"scope": "tag", "tenant_id": tenant},
        {"scope": "request", "tenant_id": tenant},
        {"scope": "tenant", "tenant_id": tenant, "scope_user_id": "alice"},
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


@pytest.mark.parametrize("scope", ["tenant", "model", "tag", "request"])
def test_every_self_service_scope_is_tenant_local(
    client: TestClient, auth: dict[str, str], scope: str
) -> None:
    own = enable(client, "exact")
    other = create_tenant(client)
    other_key = create_key(client, other["id"])
    assert (
        client.patch(
            f"/admin/tenants/{other['id']}/cache",
            headers=admin_headers(client),
            json={"mode": "exact"},
        ).status_code
        == 200
    )
    other_auth = {"Authorization": "Bearer " + other_key["key"]}
    for credentials in (auth, other_auth):
        assert (
            client.post(
                "/v1/chat/completions",
                headers={**credentials, "X-Gateway-Cache-Tags": "docs"},
                json=BODY,
            ).status_code
            == 200
        )
    flush(client)
    body: dict[str, Any] = {"scope": scope}
    if scope == "model":
        body["model"] = "mock-echo"
    elif scope == "tag":
        body["tag"] = "docs"
    elif scope == "request":
        body["request"] = BODY
    result = client.post(
        "/v1/cache/invalidate", headers={**auth, "X-Gateway-Cache-Tags": "docs"}, json=body
    )
    assert result.status_code == 200, result.text
    assert (
        client.post(
            "/v1/chat/completions", headers={**auth, "X-Gateway-Cache-Tags": "docs"}, json=BODY
        ).headers["X-Gateway-Cache"]
        == "miss"
    )
    assert (
        client.post(
            "/v1/chat/completions",
            headers={**other_auth, "X-Gateway-Cache-Tags": "docs"},
            json=BODY,
        ).headers["X-Gateway-Cache"]
        == "hit-exact"
    )
    audit = client.get(
        "/admin/cache/invalidations", headers=admin_headers(client), params={"tenant_id": own}
    ).json()
    assert audit["total"] == 1 and audit["data"][0]["actor_type"] == "tenant_key"


def test_request_validation_edges_and_restricted_alias(
    client: TestClient, auth: dict[str, str]
) -> None:
    tenant = enable(client, "exact", scope="user")
    headers = admin_headers(client)
    payload = {"tenant_id": tenant, "scope": "request", "request": BODY}
    response = client.post("/admin/cache/invalidate", headers=headers, json=payload)
    assert response.status_code == 400 and response.json()["error"]["code"] == "scope_requires_user"
    with patch("app.api.cache_invalidation.keys", side_effect=ValueError):
        response = client.post(
            "/admin/cache/invalidate", headers=headers, json={**payload, "scope_user_id": "alice"}
        )
        assert response.status_code == 400
    assert (
        client.patch(
            f"/admin/tenants/{tenant}", headers=headers, json={"allowed_models": []}
        ).status_code
        == 200
    )
    response = client.post(
        "/v1/cache/invalidate", headers=auth, json={"scope": "model", "model": "mock-echo"}
    )
    assert response.status_code == 400
    assert client.post("/v1/cache/invalidate", headers=auth, content=b"\xff").status_code == 400
    assert (
        client.post(
            "/admin/cache/invalidate",
            headers=headers,
            json={**payload, "request": {**BODY, "model": "unknown"}},
        ).status_code
        == 400
    )


@pytest.mark.parametrize("mode", ["exact", "semantic"])
def test_explicit_upstream_uses_resolved_model_generation(
    client: TestClient, auth: dict[str, str], mode: str
) -> None:
    tenant = enable(client, mode)
    state = app_of(client).state
    body = {**BODY, "model": "mock/echo"}
    assert client.post("/v1/chat/completions", headers=auth, json=body).status_code == 200
    flush(client)
    assert (
        client.post("/v1/chat/completions", headers=auth, json=body).headers["X-Gateway-Cache"]
        == "hit-exact"
    )
    assert (
        client.post(
            "/admin/cache/invalidate",
            headers=admin_headers(client),
            json={"tenant_id": tenant, "scope": "model", "model": "mock-echo"},
        ).status_code
        == 200
    )
    assert (
        client.post("/v1/chat/completions", headers=auth, json=body).headers["X-Gateway-Cache"]
        == "miss"
    )
    flush(client)
    assert client.portal is not None

    async def cleanup() -> int:
        from app.repositories.cache import CacheRepository

        async with state.database.sessions.begin() as session:
            return await CacheRepository(session).cleanup(10, 100000, state.cache.model_aliases)

    assert client.portal.call(cleanup) == (1 if mode == "semantic" else 0)
    assert (
        client.post(
            "/admin/cache/invalidate",
            headers=admin_headers(client),
            json={"tenant_id": tenant, "scope": "request", "request": body},
        ).status_code
        == 200
    )
    assert (
        client.post("/v1/chat/completions", headers=auth, json=body).headers["X-Gateway-Cache"]
        == "miss"
    )


def test_model_version_invalidates_all_tenants_only_for_one_alias(
    client: TestClient, auth: dict[str, str]
) -> None:
    enable(client, "exact")
    other = create_tenant(client)
    key = create_key(client, other["id"])
    other_auth = {"Authorization": "Bearer " + key["key"]}
    assert (
        client.patch(
            f"/admin/tenants/{other['id']}/cache",
            headers=admin_headers(client),
            json={"mode": "exact"},
        ).status_code
        == 200
    )
    unaffected = {**BODY, "model": "mock-balanced"}
    for credentials, payload in ((auth, BODY), (other_auth, BODY), (auth, unaffected)):
        assert (
            client.post("/v1/chat/completions", headers=credentials, json=payload).status_code
            == 200
        )
    flush(client)
    state = app_of(client).state
    models = state.gateway.models.models
    for index, model in enumerate(models):
        if model.name == "mock-echo":
            models[index] = model.model_copy(update={"cache_version": "2"})
    for credentials in (auth, other_auth):
        assert (
            client.post("/v1/chat/completions", headers=credentials, json=BODY).headers[
                "X-Gateway-Cache"
            ]
            == "miss"
        )
    assert (
        client.post("/v1/chat/completions", headers=auth, json=unaffected).headers[
            "X-Gateway-Cache"
        ]
        == "hit-exact"
    )


def test_request_invalidation_removes_legacy_generation_zero_row(
    client: TestClient, auth: dict[str, str]
) -> None:
    from app.schemas.chat import ChatRequest
    from app.services.cache import decode, encode
    from app.services.cache_policy import keys, legacy_request_key

    tenant = enable(client, "semantic")
    assert client.post("/v1/chat/completions", headers=auth, json=BODY).status_code == 200
    flush(client)
    state = app_of(client).state
    assert client.portal is not None

    async def legacy() -> None:
        request = ChatRequest(**BODY)
        current, _ = keys(request, UUID(tenant), "")
        old = legacy_request_key(request, UUID(tenant), "")
        blob = await state.cache.redis.command("GET", state.cache.redis_key(current))
        entry = decode(blob, state.settings.cache_max_entry_bytes)
        entry.request_hash = old
        await state.cache.redis.command("SETEX", state.cache.redis_key(old), 60, encode(entry))
        await state.cache.redis.command("DEL", state.cache.redis_key(current))
        async with state.database.sessions.begin() as session:
            row = await session.scalar(select(CacheEntry))
            assert row is not None
            row.request_hash = old

    client.portal.call(legacy)
    assert (
        client.post("/v1/chat/completions", headers=auth, json=BODY).headers["X-Gateway-Cache"]
        == "hit-semantic"
    )
    flush(client)
    response = client.post(
        "/admin/cache/invalidate",
        headers=admin_headers(client),
        json={"tenant_id": tenant, "scope": "request", "request": BODY},
    )
    assert response.status_code == 200, response.text
    assert response.json()["entries_removed"] == 1
    assert (
        client.post("/v1/chat/completions", headers=auth, json=BODY).headers["X-Gateway-Cache"]
        == "miss"
    )


@pytest.mark.parametrize("stream", [False, True])
def test_invalidation_during_admission_retains_start_generation(
    client: TestClient, auth: dict[str, str], stream: bool
) -> None:
    tenant = enable(client, "exact")
    state = app_of(client).state
    original = state.limits.admit

    async def invalidate_while_waiting(*args: Any, **kwargs: Any) -> Any:
        await state.cache.generations.bump(
            UUID(tenant),
            "tenant",
            "",
            actor_type="admin",
            actor_id="test",
            reason="admission race",
            request_id="race",
        )
        return await original(*args, **kwargs)

    with patch.object(state.limits, "admit", side_effect=invalidate_while_waiting):
        response = client.post(
            "/v1/chat/completions", headers=auth, json={**BODY, "stream": stream}
        )
        assert response.status_code == 200 and response.headers["X-Gateway-Cache"] == "miss"
    flush(client)
    # The completed request must not seed generation 1, despite waiting before lookup.
    response = client.post("/v1/chat/completions", headers=auth, json=BODY)
    assert response.status_code == 200 and response.headers["X-Gateway-Cache"] == "miss"
