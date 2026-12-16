import asyncio
import json
import runpy
import sys
from decimal import Decimal
from typing import Any, cast
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from conftest import TEST_KEY
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from starlette.applications import Starlette
from test_limits import phase5_client

from app.core.config import Settings
from app.db.models import CacheEntry, RequestLog
from app.main import create_app
from app.schemas.chat import ChatRequest
from app.services.accounting import RequestAccounting
from app.services.cache import CacheService
from app.services.cache_policy import keys
from app.services.embedding_queue import EmbedderBusy

__all__ = ["phase5_client"]

BODY: dict[str, Any] = {
    "model": "mock-echo",
    "messages": [{"role": "user", "content": "hello world"}],
    "temperature": 0.1,
}


@pytest.fixture
def cache_hit_io_budget(settings: Settings) -> None:
    # Hit and read-through behavior use real Redis and PostgreSQL. Deadline tests
    # exercise the smaller stage budgets independently of CI runner timing.
    settings.cache_command_timeout = 0.5
    settings.cache_lookup_timeout_ms = 2000
    settings.cache_semantic_vector_timeout_ms = 1000
    settings.cache_verifier_timeout_ms = 500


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


def test_overall_deadline_during_cache_lookup(client: TestClient, auth: dict[str, str]) -> None:
    enable(client, "exact")
    cache = cast(Starlette, client.app).state.cache
    with patch.object(cache, "lookup", new=AsyncMock(side_effect=TimeoutError)) as lookup:
        response = client.post("/v1/chat/completions", json=BODY, headers=auth)
    lookup.assert_awaited_once()
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "request_deadline_exceeded"


def evict_exact(client: TestClient, tenant: str, body: dict[str, Any], scope: str = "") -> None:
    cache: CacheService = cast(Starlette, client.app).state.cache
    key, _ = keys(ChatRequest(**body), UUID(tenant), scope)

    async def evict() -> None:
        assert await cache.redis.command("DEL", cache.redis_key(key)) == 1

    assert client.portal is not None
    client.portal.call(evict)


@pytest.mark.usefixtures("cache_hit_io_budget")
def test_exact_and_semantic_http(client: TestClient, auth: dict[str, str]) -> None:
    from decimal import Decimal

    enable(client)
    registry = cast(Starlette, client.app).state.gateway.models
    registry.models[0] = registry.models[0].model_copy(
        update={"input_price_per_1m": Decimal("1"), "output_price_per_1m": Decimal("2")}
    )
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
            assert [row.attempts for row in rows] == [1, 0, 0]
            assert [row.cache_status for row in rows] == ["miss", "hit_exact", "hit_semantic"]
            assert rows[1].total_tokens == rows[2].total_tokens == 0
            assert rows[1].cost == rows[2].cost == 0
            assert rows[1].saved_tokens == first.json()["usage"]["total_tokens"]
            assert rows[1].saved_cost == rows[2].saved_cost == rows[0].cost > 0
            entries = list(await session.scalars(select(CacheEntry)))
            assert len(entries) == 1 and entries[0].hit_count == 2

    assert client.portal is not None
    client.portal.call(check)


@pytest.mark.usefixtures("cache_hit_io_budget")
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
    no_store_hit = client.post(
        "/v1/chat/completions",
        headers={**auth, "X-Gateway-Cache-Control": "no-store"},
        json=BODY,
    )
    assert no_store_hit.headers["X-Gateway-Cache"] == "hit-exact"


@pytest.mark.usefixtures("cache_hit_io_budget")
def test_stream_semantic_hit(client: TestClient, auth: dict[str, str]) -> None:
    enable(client)
    seeded = client.post("/v1/chat/completions", headers=auth, json=BODY)
    assert seeded.status_code == 200, seeded.text
    flush(client)
    response = client.post(
        "/v1/chat/completions",
        headers=auth,
        json={**BODY, "stream": True, "messages": [{"role": "user", "content": "world hello"}]},
    )
    assert response.headers["X-Gateway-Cache"] == "hit-semantic", response.headers
    assert response.text.endswith("data: [DONE]\n\n")
    assert '"usage":{' not in response.text


def test_stream_exceeding_cache_limit_is_still_delivered(
    client: TestClient, auth: dict[str, str]
) -> None:
    enable(client, "exact")
    app = cast(Starlette, client.app)
    app.state.settings.cache_max_entry_bytes = 16
    for _ in range(2):
        response = client.post("/v1/chat/completions", headers=auth, json={**BODY, "stream": True})
        assert response.status_code == 200 and response.headers["X-Gateway-Cache"] == "miss"
        assert response.text.endswith("data: [DONE]\n\n")
        flush(client)

    async def reason() -> set[str | None]:
        async with app.state.database.sessions() as session:
            return set(await session.scalars(select(RequestLog.cache_skip_reason)))

    assert client.portal is not None
    assert client.portal.call(reason) == {"response_too_large"}


@pytest.mark.usefixtures("cache_hit_io_budget")
def test_hit_settlement_and_rpm(phase5_client: TestClient, auth: dict[str, str]) -> None:
    from decimal import Decimal

    client = phase5_client
    tenant = enable(client)
    app = cast(Starlette, client.app)
    admin = {"Authorization": "Bearer " + app.state.settings.admin_token.get_secret_value()}
    assert (
        client.put(
            f"/admin/tenants/{tenant}/rate-limits",
            headers=admin,
            json={"rpm_limit": 2, "tpm_limit": 10000},
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/admin/tenants/{tenant}/budget",
            headers=admin,
            json={"monthly_budget": "1", "enforcement": "hard"},
        ).status_code
        == 200
    )
    calls = app.state.limits.finish
    with patch.object(app.state.limits, "finish", wraps=calls) as finish:
        first = client.post("/v1/chat/completions", headers=auth, json=BODY)
        assert first.status_code == 200
        flush(client)
        second = client.post("/v1/chat/completions", headers=auth, json=BODY)
        assert second.headers["X-Gateway-Cache"] == "hit-exact"
        flush(client)
        args = finish.call_args_list[-1].args
        assert args[1:] == (0, Decimal(0))
        assert args[0].rate_reserved and args[0].budget_reserved
    budget = client.get(f"/admin/tenants/{tenant}/budget", headers=admin).json()
    assert Decimal(budget["reserved"]) == 0
    denied = client.post("/v1/chat/completions", headers=auth, json=BODY)
    assert denied.status_code == 429


def test_concurrent_upserts_and_mixed_hits(client: TestClient, auth: dict[str, str]) -> None:
    from concurrent.futures import ThreadPoolExecutor

    enable(client)
    with ThreadPoolExecutor(max_workers=8) as pool:
        responses = list(
            pool.map(
                lambda _: client.post("/v1/chat/completions", headers=auth, json=BODY), range(24)
            )
        )
    assert all(r.status_code == 200 for r in responses)
    flush(client)
    app = cast(Starlette, client.app)

    async def check() -> None:
        async with app.state.database.sessions() as session:
            entries = list(await session.scalars(select(CacheEntry)))
            assert len(entries) == 1
            logs = list(await session.scalars(select(RequestLog)))
            assert len(logs) == 24
            assert entries[0].hit_count == sum(r.cache_status.startswith("hit") for r in logs)
            assert all(
                r.cost == 0 and r.total_tokens == 0
                for r in logs
                if r.cache_status.startswith("hit")
            )
        assert app.state.cache.counters["writer_db_errors"] == 0

    assert client.portal is not None
    client.portal.call(check)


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


@pytest.mark.usefixtures("cache_hit_io_budget")
def test_user_scope_and_readthrough(client: TestClient, auth: dict[str, str]) -> None:
    tenant = enable(client, scope="user")
    assert (
        client.post("/v1/chat/completions", headers=auth, json=BODY).headers[
            "X-Gateway-Cache-Reason"
        ]
        == "scope_requires_user"
    )
    body = {**BODY, "user": "alice"}
    client.post("/v1/chat/completions", headers=auth, json=body)
    flush(client)
    evict_exact(client, tenant, body, scope="alice")
    other = client.post("/v1/chat/completions", headers=auth, json={**body, "user": "bob"})
    assert other.headers["X-Gateway-Cache"] == "miss"
    exact = client.post("/v1/chat/completions", headers=auth, json=body)
    assert exact.headers["X-Gateway-Cache"] == "hit-exact", exact.headers
    assert "X-Gateway-Cache-Similarity" in exact.headers
    flush(client)
    assert (
        "X-Gateway-Cache-Similarity"
        not in client.post("/v1/chat/completions", headers=auth, json=body).headers
    )


def test_tenant_isolation_every_path(client: TestClient, auth: dict[str, str]) -> None:
    original_tenant = enable(client)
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

    evict_exact(client, original_tenant, BODY)
    response = client.post(
        "/v1/chat/completions", headers={**other, "X-Gateway-Cache-Control": "no-store"}, json=BODY
    )
    assert response.headers["X-Gateway-Cache"] == "miss"


@pytest.mark.usefixtures("cache_hit_io_budget")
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
    assert stats["entry_count"] == 1, stats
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


def test_stats_filters_and_cache_validation(client: TestClient, auth: dict[str, str]) -> None:
    tenant = enable(client, "exact", ttl=60, threshold=0.99)
    client.post("/v1/chat/completions", headers=auth, json=BODY)
    flush(client)
    headers = {
        "Authorization": "Bearer "
        + cast(Starlette, client.app).state.settings.admin_token.get_secret_value()
    }
    for group in ("day", "model", "tenant"):
        response = client.get(
            "/admin/cache/stats",
            headers=headers,
            params={
                "tenant_id": tenant,
                "model": "mock-echo",
                "from": "2020-01-01T00:00:00Z",
                "to": "2099-01-01T00:00:00Z",
                "group_by": group,
            },
        )
        assert response.status_code == 200 and response.json()["entry_count"] == 1, response.text
    for patch_body in (
        {"mode": None},
        {"scope": None},
        {"ttl": 0},
        {"threshold": 0.49},
        {"mode": "unknown"},
    ):
        assert (
            client.patch(
                f"/admin/tenants/{tenant}/cache", headers=headers, json=patch_body
            ).status_code
            == 400
        )
    assert (
        client.patch(
            "/admin/tenants/00000000-0000-0000-0000-000000000000/cache",
            headers=headers,
            json={"mode": "exact"},
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/admin/tenants/{tenant}/cache", headers=headers, json={"ttl": None, "threshold": None}
        ).status_code
        == 200
    )
    import time

    assert (
        client.patch(f"/admin/tenants/{tenant}/cache", headers=headers, json={"ttl": 1}).status_code
        == 200
    )
    expiry_body = {**BODY, "messages": [{"role": "user", "content": "expiry check"}]}
    assert client.post("/v1/chat/completions", headers=auth, json=expiry_body).status_code == 200
    flush(client)
    time.sleep(1.05)
    assert (
        client.post("/v1/chat/completions", headers=auth, json=expiry_body).headers[
            "X-Gateway-Cache"
        ]
        == "miss"
    )


def test_cache_disabled_call_budget(client: TestClient, auth: dict[str, str]) -> None:
    app = cast(Starlette, client.app)
    with patch.object(
        app.state.cache.redis, "command", new=AsyncMock(side_effect=AssertionError)
    ) as command:
        response = client.post("/v1/chat/completions", headers=auth, json=BODY)
        assert response.status_code == 200
        command.assert_not_called()
    row = app.state.redis_metrics.recent[-1]
    assert row.database_queries == 1  # Cold auth only; no cache query.
    client.post("/v1/chat/completions", headers=auth, json=BODY)
    assert app.state.redis_metrics.recent[-1].database_queries == 0


def test_default_semantic_mode_and_cli_opt_in(
    client: TestClient,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = cast(Starlette, client.app)
    settings.cache_default_mode = "semantic"
    headers = {"Authorization": "Bearer " + settings.admin_token.get_secret_value()}
    created = client.post(
        "/admin/tenants", headers=headers, json={"name": "Default", "slug": "default"}
    )
    assert created.status_code == 201 and created.json()["cache_mode"] == "semantic"
    assert app.state.cache._warmed

    monkeypatch.setenv("DB_SCHEMA", settings.db_schema)
    monkeypatch.setenv("DATABASE_URL", settings.database_url.get_secret_value())
    monkeypatch.setenv("KEY_HASH_SECRET", settings.key_hash_secret.get_secret_value())
    monkeypatch.setattr(sys, "argv", ["app.cli", "seed", "--semantic-cache"])
    runpy.run_module("app.cli", run_name="__main__")
    seed = json.loads(capsys.readouterr().out)
    tenants = client.get("/admin/tenants", headers=headers).json()["data"]
    assert next(t for t in tenants if t["id"] == seed["tenant_id"])["cache_mode"] == "semantic"


def test_hard_budget_blocks_before_cache(phase5_client: TestClient, auth: dict[str, str]) -> None:
    client = phase5_client
    tenant = enable(client, "exact")
    app = cast(Starlette, client.app)
    model = app.state.gateway.models.models[0]
    app.state.gateway.models.models[0] = model.model_copy(
        update={"input_price_per_1m": Decimal("1"), "output_price_per_1m": Decimal("2")}
    )
    assert client.post("/v1/chat/completions", headers=auth, json=BODY).status_code == 200
    flush(client)
    assert (
        client.post("/v1/chat/completions", headers=auth, json=BODY).headers["X-Gateway-Cache"]
        == "hit-exact"
    )
    headers = {"Authorization": "Bearer " + app.state.settings.admin_token.get_secret_value()}
    assert (
        client.put(
            f"/admin/tenants/{tenant}/budget",
            headers=headers,
            json={"monthly_budget": "0.00000001", "enforcement": "hard"},
        ).status_code
        == 200
    )
    with patch.object(app.state.cache, "lookup", new=AsyncMock()) as lookup:
        denied = client.post("/v1/chat/completions", headers=auth, json=BODY)
        assert denied.status_code == 429, denied.text
        assert denied.json()["error"]["code"] == "insufficient_quota"
        lookup.assert_not_called()


def test_gateway_deadline_applies_during_cache_lookup(
    client: TestClient, auth: dict[str, str]
) -> None:
    enable(client, "exact")
    app = cast(Starlette, client.app)
    app.state.settings.request_deadline_seconds = 0.5

    async def slow_lookup(*args: Any) -> None:
        await asyncio.sleep(2)

    with patch.object(app.state.cache, "lookup", side_effect=slow_lookup):
        response = client.post("/v1/chat/completions", headers=auth, json=BODY)
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "request_deadline_exceeded"


def test_direct_gateway_stream_finishes_accounting(client: TestClient) -> None:
    app = cast(Starlette, client.app)

    async def stream() -> None:
        context = await app.state.authenticator.authenticate(TEST_KEY)
        request = ChatRequest(**BODY, stream=True)
        accounting = RequestAccounting(app.state.usage_logger, context, uuid4(), request)
        chunks = [
            chunk
            async for chunk in app.state.gateway.stream(
                request, context=context, accounting=accounting
            )
        ]
        assert chunks and accounting.finished

    assert client.portal is not None
    client.portal.call(stream)


def test_cache_failure_http(client: TestClient, auth: dict[str, str]) -> None:
    enable(client)
    app = cast(Starlette, client.app)
    with patch.object(
        app.state.cache.redis.batcher,
        "execute_command",
        new=AsyncMock(side_effect=__import__("redis").exceptions.ConnectionError),
    ):
        for _ in range(5):
            response = client.post(
                "/v1/chat/completions",
                headers={**auth, "X-Gateway-Cache-Control": "no-store"},
                json=BODY,
            )
            assert response.status_code == 200 and response.headers["X-Gateway-Cache"] == "miss"
        assert app.state.cache.redis.counters["guard_skipped"] >= 2
    with patch(
        "app.repositories.cache.CacheRepository.nearest", new=AsyncMock(side_effect=RuntimeError)
    ):
        response = client.post("/v1/chat/completions", headers=auth, json=BODY)
        assert response.status_code == 200


@pytest.mark.usefixtures("cache_hit_io_budget")
def test_embedder_overload_leaves_exact_hits_and_admission_intact(
    client: TestClient, auth: dict[str, str]
) -> None:
    enable(client)
    app = cast(Starlette, client.app)
    app.state.settings.cache_semantic_guard_failures = 1
    app.state.cache.semantic_guard.clock = lambda: 1.0
    assert client.post("/v1/chat/completions", headers=auth, json=BODY).status_code == 200
    flush(client)
    headers = {**auth, "X-Gateway-Cache-Control": "no-store"}
    with patch.object(
        app.state.cache.embedder, "embed", new=AsyncMock(side_effect=EmbedderBusy)
    ) as embed:
        for prompt in ("different text", "another prompt"):
            response = client.post(
                "/v1/chat/completions",
                headers=headers,
                json={**BODY, "messages": [{"role": "user", "content": prompt}]},
            )
            assert response.status_code == 200 and response.headers["X-Gateway-Cache"] == "miss"
        hit = client.post("/v1/chat/completions", headers=headers, json=BODY)
        assert hit.status_code == 200 and hit.headers["X-Gateway-Cache"] == "hit-exact"
        assert embed.await_count == 2
        assert app.state.cache.semantic_guard.state == "closed"
    flush(client)

    async def skip_reasons() -> set[str | None]:
        async with app.state.database.sessions() as session:
            return set(await session.scalars(select(RequestLog.cache_skip_reason)))

    assert client.portal is not None
    assert "embedder_busy" in client.portal.call(skip_reasons)
    assert "embedder_guard_open" not in client.portal.call(skip_reasons)


def test_unavailable_cache_redis_http(
    settings: Settings, auth: dict[str, str], unused_tcp_port: int
) -> None:
    settings.cache_redis_url = SecretStr(f"redis://127.0.0.1:{unused_tcp_port}/0")
    app = create_app(settings)
    with TestClient(app, raise_server_exceptions=False) as client:
        enable(client, "exact")
        headers = {**auth, "X-Gateway-Cache-Control": "no-store"}
        for _ in range(settings.cache_error_threshold + 2):
            response = client.post("/v1/chat/completions", headers=headers, json=BODY)
            assert response.status_code == 200 and response.headers["X-Gateway-Cache"] == "miss"
        assert app.state.cache.redis.counters["errors"] == settings.cache_error_threshold
        assert app.state.cache.redis.counters["guard_skipped"] >= 2


def test_provider_errors_keep_cache_headers(client: TestClient, auth: dict[str, str]) -> None:
    enable(client)
    failed = client.post(
        "/v1/chat/completions", headers={**auth, "X-Mock-Failure": "bad_request"}, json=BODY
    )
    assert failed.status_code == 400 and failed.headers["X-Gateway-Cache"] == "miss"
    flush(client)
    assert (
        client.post("/v1/chat/completions", headers=auth, json=BODY).headers["X-Gateway-Cache"]
        == "miss"
    )


def test_fallback_stores_one_result(client: TestClient, auth: dict[str, str]) -> None:
    enable(client)
    app = cast(Starlette, client.app)
    app.state.settings.retry_base_delay_ms = 0
    body = {**BODY, "model": "mock-primary"}
    first = client.post("/v1/chat/completions", headers=auth, json=body)
    assert first.status_code == 200 and int(first.headers["X-Gateway-Attempts"]) > 1
    flush(client)
    second = client.post("/v1/chat/completions", headers=auth, json=body)
    assert second.headers["X-Gateway-Cache"] == "hit-exact"

    async def check() -> None:
        async with app.state.database.sessions() as session:
            rows = list(await session.scalars(select(CacheEntry)))
            assert len(rows) == 1
            assert rows[0].model_alias == "mock-primary"
            assert rows[0].original_model == "echo"

    assert client.portal is not None
    client.portal.call(check)


def test_stream_failure_never_stored(client: TestClient, auth: dict[str, str]) -> None:
    enable(client)
    failed = client.post(
        "/v1/chat/completions",
        headers={**auth, "X-Mock-Failure": "malformed_stream"},
        json={**BODY, "stream": True},
    )
    assert "provider_error" in failed.text
    flush(client)
    assert (
        client.post("/v1/chat/completions", headers=auth, json=BODY).headers["X-Gateway-Cache"]
        == "miss"
    )
