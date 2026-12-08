from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.applications import Starlette

from app.db.models import CacheEntry, RequestLog

BODY: dict[str, Any] = {
    "model": "mock-echo",
    "messages": [{"role": "user", "content": "hello world"}],
    "temperature": 0.1,
}


def enable(client: TestClient, mode: str = "semantic", **extra: Any) -> str:
    headers = {
        "Authorization": "Bearer "
        + cast(Starlette, client.app).state.settings.admin_token.get_secret_value()
    }
    tenant = client.get("/admin/tenants", headers=headers).json()["data"][0]["id"]
    response = client.patch(
        f"/admin/tenants/{tenant}/cache", headers=headers, json={"mode": mode, **extra}
    )
    assert response.status_code == 200, response.text
    return str(tenant)


def flush(client: TestClient) -> None:
    assert client.portal is not None

    async def drain() -> None:
        await cast(Starlette, client.app).state.cache.flush()
        await cast(Starlette, client.app).state.usage_logger.flush()

    client.portal.call(drain)


def test_exact_and_semantic_http(client: TestClient, auth: dict[str, str]) -> None:
    enable(client)
    first = client.post("/v1/chat/completions", headers=auth, json=BODY)
    assert first.status_code == 200, first.text
    assert first.headers["X-Gateway-Cache"] == "miss"
    flush(client)
    second = client.post("/v1/chat/completions", headers=auth, json=BODY)
    assert second.status_code == 200, second.text
    assert second.headers["X-Gateway-Cache"] == "hit-exact"
    assert second.json()["id"] != first.json()["id"]
    assert second.json()["usage"] == first.json()["usage"]
    assert second.headers["X-Gateway-Provider"] == "cache"
    other = {**BODY, "messages": [{"role": "user", "content": "world hello"}]}
    third = client.post("/v1/chat/completions", headers=auth, json=other)
    assert third.headers["X-Gateway-Cache"] == "hit-semantic", third.text
    flush(client)

    async def check() -> None:
        async with cast(Starlette, client.app).state.database.sessions() as session:
            rows = list(await session.scalars(select(RequestLog).order_by(RequestLog.created_at)))
            assert len(rows) == 3
            assert rows[1].total_tokens == rows[2].total_tokens == 0
            assert rows[1].cost == rows[2].cost == 0
            assert rows[1].saved_tokens == first.json()["usage"]["total_tokens"]
            assert rows[1].saved_cost == rows[0].cost
            assert len(list(await session.scalars(select(CacheEntry)))) == 1

    assert client.portal is not None
    client.portal.call(check)


def test_streaming_cache(client: TestClient, auth: dict[str, str]) -> None:
    enable(client)
    request = {**BODY, "stream": True, "stream_options": {"include_usage": True}}
    first = client.post("/v1/chat/completions", headers=auth, json=request)
    assert first.status_code == 200, first.text
    flush(client)
    second = client.post("/v1/chat/completions", headers=auth, json=request)
    assert second.headers["X-Gateway-Cache"] == "hit-exact", second.text
    assert second.text.endswith("data: [DONE]\n\n")
    assert '"usage":' in second.text
    assert '"finish_reason":"stop"' in second.text


def test_disabled_and_controls(client: TestClient, auth: dict[str, str]) -> None:
    response = client.post("/v1/chat/completions", headers=auth, json=BODY)
    assert response.headers["X-Gateway-Cache-Reason"] == "cache_disabled"
    enable(client, "exact")
    for control, label in (("bypass", "bypass"), ("no-store", "miss"), ("no-cache", "miss")):
        response = client.post(
            "/v1/chat/completions", headers={**auth, "X-Gateway-Cache-Control": control}, json=BODY
        )
        assert response.headers["X-Gateway-Cache"] == label
        flush(client)
    hit = client.post("/v1/chat/completions", headers=auth, json=BODY)
    assert hit.headers["X-Gateway-Cache"] == "hit-exact"


@pytest.mark.parametrize(
    "change",
    [
        {"model": "mock-primary"},
        {"top_p": 0.9},
        {"temperature": 0.15},
        {"seed": 5},
        {"max_tokens": 10},
        {"stop": "xxx"},
        {
            "messages": [
                {"role": "system", "content": "new context"},
                {"role": "user", "content": "hello world"},
            ]
        },
        {"messages": [{"role": "user", "content": "something completely different"}]},
    ],
)
def test_different_context_misses(
    client: TestClient, auth: dict[str, str], change: dict[str, Any]
) -> None:
    enable(client)
    assert client.post("/v1/chat/completions", headers=auth, json=BODY).status_code == 200
    flush(client)
    response = client.post("/v1/chat/completions", headers=auth, json={**BODY, **change})
    assert response.headers["X-Gateway-Cache"] == "miss", response.text


def test_user_scope_and_readthrough(client: TestClient, auth: dict[str, str]) -> None:
    enable(client, scope="user")
    assert (
        client.post("/v1/chat/completions", headers=auth, json=BODY).headers[
            "X-Gateway-Cache-Reason"
        ]
        == "scope_requires_user"
    )
    body = {**BODY, "user": "alice"}
    client.post("/v1/chat/completions", headers=auth, json=body)
    flush(client)
    app = cast(Starlette, client.app)

    async def evict_exact() -> None:
        await app.state.cache.redis.command("FLUSHDB")

    assert client.portal is not None
    client.portal.call(evict_exact)
    other = client.post("/v1/chat/completions", headers=auth, json={**body, "user": "bob"})
    assert other.headers["X-Gateway-Cache"] == "miss"
    exact = client.post("/v1/chat/completions", headers=auth, json=body)
    assert exact.headers["X-Gateway-Cache"] == "hit-exact"
    assert "X-Gateway-Cache-Similarity" in exact.headers
    flush(client)
    assert (
        "X-Gateway-Cache-Similarity"
        not in client.post("/v1/chat/completions", headers=auth, json=body).headers
    )


def test_tenant_isolation_every_path(client: TestClient, auth: dict[str, str]) -> None:
    enable(client)
    admin = {
        "Authorization": "Bearer "
        + cast(Starlette, client.app).state.settings.admin_token.get_secret_value()
    }
    tenant = client.post(
        "/admin/tenants", headers=admin, json={"name": "Other", "slug": "other"}
    ).json()["id"]
    client.patch(f"/admin/tenants/{tenant}/cache", headers=admin, json={"mode": "semantic"})
    key = client.post(f"/admin/tenants/{tenant}/keys", headers=admin, json={}).json()["key"]
    other = {"Authorization": "Bearer " + key}
    client.post("/v1/chat/completions", headers=auth, json=BODY)
    flush(client)
    for body in (BODY, {**BODY, "messages": [{"role": "user", "content": "world hello"}]}):
        response = client.post(
            "/v1/chat/completions",
            headers={**other, "X-Gateway-Cache-Control": "no-store"},
            json=body,
        )
        assert response.headers["X-Gateway-Cache"] == "miss"

    async def evict() -> None:
        await cast(Starlette, client.app).state.cache.redis.command("FLUSHDB")

    assert client.portal is not None
    client.portal.call(evict)
    response = client.post(
        "/v1/chat/completions", headers={**other, "X-Gateway-Cache-Control": "no-store"}, json=BODY
    )
    assert response.headers["X-Gateway-Cache"] == "miss"


def test_multiturn_exact_only_and_stats(client: TestClient, auth: dict[str, str]) -> None:
    tenant = enable(client)
    body = {
        **BODY,
        "messages": [
            *BODY["messages"],
            {"role": "assistant", "content": "previous"},
            {"role": "user", "content": "hello again"},
        ],
    }
    app = cast(Starlette, client.app)
    with patch.object(app.state.cache.embedder, "embed", new=AsyncMock(side_effect=AssertionError)):
        client.post("/v1/chat/completions", headers=auth, json=body)
        flush(client)
        assert (
            client.post("/v1/chat/completions", headers=auth, json=body).headers["X-Gateway-Cache"]
            == "hit-exact"
        )
    flush(client)
    headers = {"Authorization": "Bearer " + app.state.settings.admin_token.get_secret_value()}
    stats = client.get("/admin/cache/stats", headers=headers, params={"tenant_id": tenant}).json()
    assert stats["data"][0]["exact_hits"] == 1, stats
    assert stats["entry_count"] == 1
    assert client.get("/admin/usage", headers=headers).json()["data"][0]["cache_hit_rate"] == "0.5"
    assert client.get("/admin/cache/stats", headers=auth).status_code == 401
    assert (
        client.get(
            "/admin/cache/stats?from=2026-01-02T00:00:00Z&to=2026-01-01T00:00:00Z", headers=headers
        ).status_code
        == 400
    )


@pytest.mark.parametrize(
    "body,reason",
    [
        ({"tools": [{"type": "function"}]}, "tools_present"),
        ({"temperature": 1}, "temperature_too_high"),
        ({"n": 2}, "multiple_choices"),
        ({"max_tokens": 1}, "response_finish_reason"),
    ],
)
def test_noncacheable_http(
    client: TestClient, auth: dict[str, str], body: dict[str, Any], reason: str
) -> None:
    enable(client)
    for _ in range(2):
        response = client.post("/v1/chat/completions", headers=auth, json={**BODY, **body})
        assert response.headers["X-Gateway-Cache"] in ("skip", "miss")
        flush(client)

    async def check() -> None:
        async with cast(Starlette, client.app).state.database.sessions() as session:
            rows = list(await session.scalars(select(RequestLog)))
            assert all(row.cache_skip_reason == reason for row in rows)

    assert client.portal is not None
    client.portal.call(check)
