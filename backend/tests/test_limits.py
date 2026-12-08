import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from redis.exceptions import ConnectionError
from test_api import BODY
from test_logging import logs
from test_tenants import app_of

from app.core.auth import AuthContext
from app.core.config import Settings
from app.core.errors import GatewayError
from app.db.session import Database
from app.registry.models import ModelRegistry
from app.services.limits import (
    Admission,
    LimitService,
    currency,
    effective_limits,
    period_bounds,
    units,
)
from app.services.redis_runtime import RedisRuntime


@pytest.fixture
async def limits(settings: Settings) -> AsyncIterator[LimitService]:
    settings.redis_url = SecretStr(os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:56379/1"))
    settings.redis_prefix = "test_" + uuid4().hex
    settings.redis_command_timeout = 2
    settings.redis_connect_timeout = 2
    runtime = RedisRuntime(settings)
    assert await runtime.ready(), "Real Redis required: docker compose up -d --wait redis"
    database = Database(settings)
    service = LimitService(
        runtime, database.sessions, settings, ModelRegistry.load(settings.models_path)
    )
    await service.start()
    await service.close()  # Deterministic tests drive maintenance explicitly.
    yield service
    keys = [key async for key in runtime.client.scan_iter(settings.redis_prefix + ":*")]
    if keys:
        await runtime.client.delete(*keys)
    await runtime.close()
    await database.close()


def client_of(limits: LimitService) -> Any:
    return limits.redis.client


def admission(limits: LimitService, **changes: Any) -> Admission:
    context = AuthContext(uuid4(), "test", uuid4(), None, monthly_budget=Decimal("1"), **changes)
    return Admission(
        context, uuid4().hex, datetime(2026, 12, 1, tzinfo=UTC), 10, 10, [2, 20, 2, 20]
    )


async def rate(
    limits: LimitService, item: Admission, mode: str, tokens: int, now: float
) -> list[Any]:
    result = await limits.rate(item, mode, tokens, now)
    assert result is not None
    return result


async def test_bucket_refill_atomic_rejection_and_retry(limits: LimitService) -> None:
    item = admission(limits)
    first = await rate(limits, item, "reserve", 10, 100)
    assert first[0] == 1 and first[3] == [[2, 1, 30], [20, 10, 30]] * 2
    item.id = uuid4().hex
    assert (await rate(limits, item, "reserve", 10, 100))[0] == 1
    before = [await client_of(limits).hgetall(key) for key in limits.rate_keys(item)[:4]]
    rejected = await rate(limits, item, "reserve", 10, 100)
    assert rejected[:3] == [0, 1, 30]
    assert before == [await client_of(limits).hgetall(key) for key in limits.rate_keys(item)[:4]]
    item.id = uuid4().hex
    assert (await rate(limits, item, "reserve", 10, 130))[0] == 1
    headers = limits.rate_headers(first)
    assert headers["X-RateLimit-Remaining-Tokens"] == "10"
    assert headers["X-RateLimit-Reset-Requests"] == "30"


@pytest.mark.parametrize("actual,expected", [(0, 20), (4, 16), (30, 0)])
async def test_token_reconcile(limits: LimitService, actual: int, expected: int) -> None:
    item = admission(limits)
    assert (await rate(limits, item, "reserve", 10, 100))[0] == 1
    result = await rate(limits, item, "finish", actual, 100)
    assert result[3][1][1] == expected
    assert (await rate(limits, item, "finish", actual, 100)) == [1]
    if actual == 30:
        assert float(await client_of(limits).hget(limits.rate_keys(item)[1], "tokens")) == -10


async def test_scope_rejection_does_not_consume_other_scope(limits: LimitService) -> None:
    item = admission(limits)
    item.limits = [10, 100, 1, 100]
    assert (await rate(limits, item, "reserve", 10, 100))[0] == 1
    item.id = uuid4().hex
    assert (await rate(limits, item, "reserve", 10, 100))[:3] == [0, 3, 60]
    assert float(await client_of(limits).hget(limits.rate_keys(item)[0], "tokens")) == 9
    item.limits = [10, 5, 10, 100]
    assert (await rate(limits, item, "reserve", 10, 100))[1] == 2


async def test_burst_and_script_flush(limits: LimitService) -> None:
    limits.settings.rate_burst_multiplier = 2
    item = admission(limits)
    for _ in range(4):
        item.id = uuid4().hex
        assert (await rate(limits, item, "reserve", 10, 100))[0] == 1
    await client_of(limits).script_flush()
    assert (await rate(limits, item, "reserve", 10, 100))[0] == 0


async def test_concurrent_rate_multiple_services(limits: LimitService) -> None:
    base = admission(limits)
    other = LimitService(limits.redis, limits.sessions, limits.settings, limits.models)

    async def attempt(index: int) -> bool:
        item = Admission(base.context, str(index), base.period, 10, 0, [100, 1000, 100, 1000])
        result = await (limits if index % 2 else other).rate(item, "reserve", 10, 100)
        assert result is not None
        return bool(result[0])

    assert sum(await asyncio.gather(*(attempt(i) for i in range(500)))) == 100


async def test_budget_reserve_reconcile_reap_and_exact_money(limits: LimitService) -> None:
    item = admission(limits)
    # Avoid DB rebuild for an artificial tenant; exercise exact values above 2**53.
    keys = limits.budget_keys(item.context.tenant_id, item.period)
    await client_of(limits).hset(keys[0], mapping={"spend": "9007199254740993", "reserved": "0"})
    result = await limits.budget(item, "reserve", 123, now=100)
    assert result == ["ok", "9007199254740993", "123", "exceeded"]
    assert await limits.budget(item, "finish", 17, now=100) == [
        "ok",
        "9007199254741010",
        "0",
        "exceeded",
    ]
    assert await limits.budget(item, "finish", 17, now=100) == [
        "ok",
        "9007199254741010",
        "0",
        "exceeded",
    ]
    item.id = "crashed"
    await limits.budget(item, "reserve", 100, now=100)
    result = await limits.budget(item, "read", 0, now=100 + limits.settings.reservation_ttl_seconds)
    assert result is not None and result[2] == "0"
    # A completion arriving after the reaper must still charge exactly once.
    result = await limits.budget(item, "finish", 3, now=500)
    assert result is not None and result[1] == "9007199254741013"
    assert await client_of(limits).ttl(keys[0]) > 0


async def test_budget_concurrency_and_threshold_once(limits: LimitService) -> None:
    base = admission(limits)
    keys = limits.budget_keys(base.context.tenant_id, base.period)
    await client_of(limits).hset(keys[0], mapping={"spend": "0", "reserved": "0"})

    async def attempt(index: int) -> None:
        item = Admission(base.context, str(index), base.period, 0, 0, [0] * 4)
        await limits.budget(item, "reserve", 1_000_000, now=100)
        await limits.budget(item, "finish", 1_000_000, now=100)

    await asyncio.gather(*(attempt(i) for i in range(200)))
    assert await client_of(limits).hget(keys[0], "spend") == "200000000"
    assert await client_of(limits).hget(keys[0], "reserved") == "0"
    assert set(await client_of(limits).hkeys(keys[4])) == {
        "warning:80",
        "warning:95",
        "exceeded:",
    }


def test_resolution_money_month_and_estimates(settings: Settings) -> None:
    context = AuthContext(uuid4(), "t", uuid4(), None)
    settings.default_rpm, settings.default_tpm = 100, 1000
    assert effective_limits(context, settings) == [100, 1000, 100, 1000]
    context = AuthContext(uuid4(), "t", uuid4(), None, 0, 20, 10, 200)
    assert effective_limits(context, settings) == [0, 20, 10, 200]
    context = AuthContext(uuid4(), "t", uuid4(), None, tenant_rpm=10, tenant_tpm=200)
    assert effective_limits(context, settings) == [10, 200, 10, 200]
    assert sum(units(Decimal("0.00000001")) for _ in range(100_000)) == 100_000
    assert currency(123456789012345678) == Decimal("1234567890.12345678")
    assert period_bounds(datetime(2026, 12, 31, tzinfo=UTC))[1] == datetime(2027, 1, 1, tzinfo=UTC)


async def test_runtime_failure_guard_timeout_recovery(limits: LimitService) -> None:
    runtime = limits.redis
    runtime.settings.redis_command_timeout = 0.01
    failure = AsyncMock(side_effect=ConnectionError("unreachable"))
    for _ in range(3):
        assert await runtime.call(failure) is None
    assert await runtime.call(failure) is None
    assert failure.await_count == 3 and runtime.counters["guard_skipped"] == 1
    runtime.blocked_until = 0
    runtime.settings.redis_command_timeout = 2
    assert await runtime.ready()

    async def slow() -> bool:
        await asyncio.sleep(1)
        return True

    runtime.settings.redis_command_timeout = 0.01
    assert await runtime.call(slow) is None
    runtime.settings.redis_fail_open = False
    with pytest.raises(GatewayError, match="Redis accounting"):
        await runtime.call(failure)
    runtime.settings.redis_command_timeout = 2
    assert await runtime.ready()


@pytest.fixture
def phase5_client(settings: Settings) -> Any:
    settings.redis_command_timeout = 0.5
    settings.redis_connect_timeout = 0.5
    settings.redis_prefix = "http_" + uuid4().hex
    from app.main import create_app

    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        yield client


def tenant_id(client: TestClient, settings: Settings) -> str:
    response = client.get("/admin/tenants", headers=admin(settings))
    return str(response.json()["data"][0]["id"])


def admin(settings: Settings) -> dict[str, str]:
    return {"Authorization": "Bearer " + settings.admin_token.get_secret_value()}


@pytest.mark.parametrize("stream", [False, True])
def test_http_rpm_sampling_and_admin(
    phase5_client: TestClient, settings: Settings, auth: dict[str, str], stream: bool
) -> None:
    client = phase5_client
    identity = tenant_id(client, settings)
    path = f"/admin/tenants/{identity}/rate-limits"
    assert client.put(path, json={"rpm_limit": 1}, headers=admin(settings)).status_code == 200
    body = {**BODY, "stream": stream}
    first = client.post("/v1/chat/completions", json=body, headers=auth)
    assert first.status_code == 200 and first.headers["X-RateLimit-Remaining-Requests"] == "0"
    for _ in range(15):
        response = client.post("/v1/chat/completions", json=body, headers=auth)
        assert response.status_code == 429
        assert response.json()["error"]["type"] == "rate_limit_exceeded"
        assert "rpm" in response.json()["error"]["message"]
        assert int(response.headers["Retry-After"]) >= 59
    rows = logs(client)
    assert len(rows) == 11 and sum(row.attempts for row in rows) == 1
    assert all(row.cost == 0 and row.http_status == 429 for row in rows[1:])
    usage = client.get("/admin/usage", headers=admin(settings)).json()["data"][0]
    assert usage["rate_limited_count"] == 10
    assert app_of(client).state.limits.counters["rejection_logs_suppressed"] == 5
    assert client.put(path, json={"rpm_limit": -1}, headers=admin(settings)).status_code == 422
    assert (
        client.get(f"/admin/tenants/{uuid4()}/rate-limits", headers=admin(settings)).status_code
        == 404
    )
    key = client.get(f"/admin/tenants/{identity}/keys", headers=admin(settings)).json()["data"][0][
        "id"
    ]
    key_path = f"/admin/keys/{key}/rate-limits"
    assert client.put(key_path, json={"tpm_limit": 3}, headers=admin(settings)).status_code == 200
    assert client.get(key_path, headers=admin(settings)).json()["tpm_limit"] == 3


@pytest.mark.parametrize("enforcement", ["soft", "hard"])
def test_http_budget_modes(
    phase5_client: TestClient, settings: Settings, auth: dict[str, str], enforcement: str
) -> None:
    client = phase5_client
    identity = tenant_id(client, settings)
    path = f"/admin/tenants/{identity}/budget"
    result = client.put(
        path,
        json={"monthly_budget": "0", "enforcement": enforcement, "warn_thresholds": [95, 80, 80]},
        headers=admin(settings),
    )
    assert result.status_code == 200 and result.json()["warn_thresholds"] == [80, 95]
    response = client.post("/v1/chat/completions", json=BODY, headers=auth)
    if enforcement == "soft":
        assert (
            response.status_code == 200 and response.headers["X-Gateway-Budget-State"] == "exceeded"
        )
    else:
        assert (
            response.status_code == 429 and response.json()["error"]["code"] == "insufficient_quota"
        )
        assert logs(client)[0].attempts == 0
    snapshot = client.get(path, headers=admin(settings))
    assert snapshot.json()["reserved"] == "0"
    events = client.get(
        "/admin/budget-events", params={"tenant_id": identity}, headers=admin(settings)
    ).json()["data"]
    kinds = [event["kind"] for event in events]
    assert kinds.count("warning") == 2 and kinds.count("exceeded") == 1
    assert kinds.count("hard_block_started") == int(enforcement == "hard")
    assert (
        client.get("/admin/budgets", params={"state": "exceeded"}, headers=admin(settings)).json()[
            "total"
        ]
        == 1
    )
    assert client.post(path + "/reconcile", headers=admin(settings)).status_code == 200
    for payload in ({"monthly_budget": "-1"}, {"enforcement": "other"}, {"warn_thresholds": [101]}):
        assert client.put(path, json=payload, headers=admin(settings)).status_code == 422


def test_http_tpm_and_failure_refund(
    phase5_client: TestClient, settings: Settings, auth: dict[str, str]
) -> None:
    client = phase5_client
    identity = tenant_id(client, settings)
    path = f"/admin/tenants/{identity}/rate-limits"
    client.put(path, json={"tpm_limit": 15}, headers=admin(settings))
    response = client.post("/v1/chat/completions", json={**BODY, "max_tokens": 100}, headers=auth)
    assert response.status_code == 429 and "tpm" in response.json()["error"]["message"]
    response = client.post(
        "/v1/chat/completions",
        json={**BODY, "max_tokens": 1},
        headers={**auth, "X-Mock-Failure": "bad_request"},
    )
    assert response.status_code == 400
    response = client.post("/v1/chat/completions", json={**BODY, "max_tokens": 1}, headers=auth)
    assert response.status_code == 200


@pytest.mark.parametrize("fail_open", [True, False])
def test_http_redis_down(phase5_client: TestClient, auth: dict[str, str], fail_open: bool) -> None:
    client = phase5_client
    state = app_of(client).state
    state.settings.redis_fail_open = fail_open
    state.settings.default_rpm = 100
    with patch.object(state.redis.batcher, "execute", new=AsyncMock(side_effect=ConnectionError())):
        response = client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert response.status_code == (200 if fail_open else 503)
    if not fail_open:
        assert response.json()["error"]["code"] == "redis_unavailable"
