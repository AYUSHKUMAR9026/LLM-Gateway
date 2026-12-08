import asyncio
from dataclasses import replace
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError, RedisError
from test_api import BODY
from test_limits import admin, admission, client_of, limits, phase5_client, tenant_id
from test_tenants import app_of

from app.core.auth import AuthContext
from app.core.config import Settings
from app.core.errors import GatewayError
from app.repositories.budgets import BudgetRepository
from app.schemas.chat import ChatRequest
from app.services.accounting import RequestAccounting
from app.services.gateway import Gateway
from app.services.limits import LimitService
from app.services.redis_metrics import RedisMetrics, RequestRedisMetrics, bind, provider_started
from app.services.usage_logger import UsageLogger

__all__ = ["limits", "phase5_client"]


@pytest.mark.parametrize("scope", range(4))
@pytest.mark.parametrize("budget", [False, True])
@pytest.mark.parametrize("hard", [False, True])
async def test_combined_rejection_atomic(
    limits: LimitService, scope: int, budget: bool, hard: bool
) -> None:
    item = admission(limits)
    item.context = replace(
        item.context,
        monthly_budget=Decimal("1") if budget else None,
        budget_enforcement="hard" if hard else "soft",
    )
    item.limits = [100, 100, 100, 100]
    item.limits[scope] = 1 if scope % 2 == 0 else 10
    keys = limits.rate_keys(item) + limits.budget_keys(item.context.tenant_id, item.period)
    if budget:
        assert await limits.initialize(item.context.tenant_id, item.period)
    first = await limits.combined(item, "reserve", 10, 10, 100)
    assert first and first[0] == "ok"
    item.id = str(uuid4())
    before = [await client_of(limits).dump(key) for key in keys]
    rejected = await limits.combined(item, "reserve", 10, 10, 100)
    assert rejected and rejected[0] == "rate_limited"
    assert rejected[1][1] == scope + 1
    assert rejected[1][2] == 60
    assert before == [await client_of(limits).dump(key) for key in keys]


async def test_hard_budget_rejection_consumes_no_rate(limits: LimitService) -> None:
    item = admission(limits)
    item.context = replace(item.context, monthly_budget=Decimal(0), budget_enforcement="hard")
    assert await limits.initialize(item.context.tenant_id, item.period)
    result = await limits.combined(item, "reserve", 10, 10, 100)
    assert result and result[0] == "blocked"
    assert not any([await client_of(limits).exists(key) for key in limits.rate_keys(item)])
    with pytest.raises(GatewayError) as caught:
        await limits.admit(item.context, ChatRequest(**BODY), "mock-echo", uuid4())
    assert caught.value.code == "insufficient_quota"


@pytest.mark.parametrize("actual", [0, 4, 30])
async def test_combined_reconcile_exact_and_idempotent(limits: LimitService, actual: int) -> None:
    item = admission(limits)
    assert await limits.initialize(item.context.tenant_id, item.period)
    result = await limits.combined(item, "reserve", 10, 100, 100)
    assert result and result[0] == "ok"
    item.rate_reserved = item.budget_reserved = True
    await limits.combined(item, "finish", actual, actual, 100)
    await limits.combined(item, "finish", actual, actual, 100)
    keys = limits.budget_keys(item.context.tenant_id, item.period)
    assert await client_of(limits).hmget(keys[0], "spend", "reserved") == [str(actual), "0"]
    assert float(await client_of(limits).hget(limits.rate_keys(item)[1], "tokens")) == 20 - actual


async def test_noop_has_zero_commands_even_when_redis_down(limits: LimitService) -> None:
    context = AuthContext(uuid4(), "t", uuid4(), None, resolved_limits=(0, 0, 0, 0))
    with patch.object(limits.redis, "script", new=AsyncMock(side_effect=AssertionError)) as script:
        item = await limits.admit(context, ChatRequest(**BODY), "mock-echo", uuid4())
        await limits.finish(item, 10, Decimal("1"))
    script.assert_not_called()
    assert item.headers["X-RateLimit-Limit-Tokens"] == "0"


def test_http_command_bound_and_after_response(
    phase5_client: TestClient, settings: Settings, auth: dict[str, str]
) -> None:
    client = phase5_client
    identity = tenant_id(client, settings)
    assert (
        client.put(
            f"/admin/tenants/{identity}/rate-limits",
            json={"rpm_limit": 1000, "tpm_limit": 10000},
            headers=admin(settings),
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/admin/tenants/{identity}/budget",
            json={"monthly_budget": "100"},
            headers=admin(settings),
        ).status_code
        == 200
    )
    assert client.post("/v1/chat/completions", json=BODY, headers=auth).status_code == 200
    response = client.get("/admin/redis", headers=admin(settings))
    metric = response.json()["recent_requests"][-1]
    assert metric["command_count"] == 2
    assert metric["by_phase"] == {"before_provider": 1, "after_response": 1}
    assert metric["completed"] and metric["total_wait_ms"] >= 0
    assert all(command["command"] == "EVALSHA" for command in metric["commands"])
    assert client.get("/admin/redis", headers=auth).status_code == 401
    assert client.get("/admin/redis?limit=101", headers=admin(settings)).status_code == 400
    assert settings.redis_url.get_secret_value() not in response.text
    state = app_of(client).state
    snapshot = next(iter(state.authenticator.cache.values()))[1]
    assert snapshot.context.resolved_limits == (1000, 10000, 1000, 10000)
    assert (
        client.put(
            f"/admin/tenants/{identity}/rate-limits",
            json={"rpm_limit": 0, "tpm_limit": 0},
            headers=admin(settings),
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/admin/tenants/{identity}/budget",
            json={"monthly_budget": None},
            headers=admin(settings),
        ).status_code
        == 200
    )
    assert client.post("/v1/chat/completions", json=BODY, headers=auth).status_code == 200
    assert (
        client.get("/admin/redis", headers=admin(settings)).json()["recent_requests"][-1][
            "command_count"
        ]
        == 0
    )


async def test_retry_no_log_lost_reply_and_counter_loss(limits: LimitService) -> None:
    item = admission(limits)
    assert await limits.initialize(item.context.tenant_id, item.period)
    assert await limits.combined(item, "reserve", 10, 100)
    item.rate_reserved = item.budget_reserved = True
    with patch.object(limits.redis, "script", new=AsyncMock(return_value=None)):
        await limits.finish(item, 4, Decimal("0.00000004"))
    assert len(limits.pending) == 1
    await limits.retry_pending()
    assert not limits.pending
    keys = limits.budget_keys(item.context.tenant_id, item.period)
    assert await client_of(limits).hmget(keys[0], "spend", "reserved") == ["4", "0"]
    # Simulate a successful script whose network reply was lost.
    limits.pending.append((item, 4, 4, 0))
    await limits.retry_pending()
    assert await client_of(limits).hget(keys[0], "spend") == "4"
    item.id = str(uuid4())
    await limits.combined(item, "reserve", 10, 100)
    limits.pending.append((item, 4, 4, 0))
    await client_of(limits).delete(keys[0])
    await limits.retry_pending()
    assert await client_of(limits).hmget(keys[0], "spend", "reserved") == ["4", "0"]


async def test_retry_logged_cost_repairs_without_double_charge(limits: LimitService) -> None:
    item = admission(limits)
    assert await limits.initialize(item.context.tenant_id, item.period)
    await limits.combined(item, "reserve", 10, 100)
    item.rate_reserved = item.budget_reserved = True
    limits.pending.append((item, 4, 4, 0))
    with (
        patch.object(BudgetRepository, "has_request", new=AsyncMock(return_value=True)),
        patch.object(BudgetRepository, "spend", new=AsyncMock(return_value=Decimal("0.00000004"))),
    ):
        await limits.retry_pending()
    assert not limits.pending
    keys = limits.budget_keys(item.context.tenant_id, item.period)
    assert await client_of(limits).hmget(keys[0], "spend", "reserved") == ["4", "0"]
    assert "reconciled_adjustment:" in await client_of(limits).hgetall(keys[4])


async def test_retry_queue_bounds_and_exhaustion(limits: LimitService) -> None:
    item = admission(limits)
    limits.settings.redis_reconcile_queue_size = 1
    with patch.object(limits, "combined", new=AsyncMock(return_value=None)):
        await limits.finish(item, 4, Decimal(0))
        await limits.finish(item, 4, Decimal(0))
        for _ in range(3):
            await limits.retry_pending()
    assert not limits.pending
    assert limits.counters["reconcile_queue_overflow"] == 1
    assert limits.counters["reconcile_retry_exhausted"] == 1


def test_metrics_are_bounded_and_context_is_reset() -> None:
    metrics = RedisMetrics(1)
    first = RequestRedisMetrics("first")
    metrics.recent.append(first)
    provider_started()
    with bind(first):
        metrics.record("EVALSHA", 1)
        provider_started()
        metrics.record("EVALSHA", 2)
        first.response_sent = True
        metrics.record("EVALSHA", 3)
    metrics.record("PING", 4)
    assert first.snapshot()["by_phase"] == {
        "before_provider": 1,
        "after_provider": 1,
        "after_response": 1,
    }
    metrics.recent.append(RequestRedisMetrics("second"))
    assert metrics.snapshot()["recent_requests"][0]["request_id"] == "second"
    assert metrics.wait_ms == 10


async def test_prewarm_bounds_and_errors(limits: LimitService) -> None:
    runtime = limits.redis
    runtime.settings.redis_prewarm_connections = 3
    await runtime.prewarm()
    assert len(runtime.pool._available_connections) >= 3
    with patch.object(runtime.pool, "get_connection", new=AsyncMock(side_effect=ConnectionError)):
        await runtime.prewarm()
    assert runtime.counters["prewarm_errors"] == 5


@pytest.mark.parametrize("hard,expected", [(False, 100), (True, 10)])
async def test_combined_concurrent_instances(
    limits: LimitService, hard: bool, expected: int
) -> None:
    item = admission(limits)
    item.context = replace(
        item.context,
        monthly_budget=Decimal("0.000001"),
        budget_enforcement="hard" if hard else "soft",
    )
    item.limits = [100, 1000, 100, 1000]
    assert await limits.initialize(item.context.tenant_id, item.period)
    other = LimitService(limits.redis, limits.sessions, limits.settings, limits.models)
    items = [replace(item, id=str(uuid4())) for _ in range(100)]
    results = await asyncio.gather(
        *(
            (limits if i % 2 else other).combined(request, "reserve", 10, 10, 100)
            for i, request in enumerate(items)
        )
    )
    admitted = [
        request
        for request, result in zip(items, results, strict=True)
        if result and result[0] == "ok"
    ]
    assert len(admitted) == expected
    for request in admitted:
        request.rate_reserved = request.budget_reserved = True
    await asyncio.gather(*(limits.combined(request, "finish", 4, 4, 100) for request in admitted))
    keys = limits.budget_keys(item.context.tenant_id, item.period)
    assert await client_of(limits).hmget(keys[0], "spend", "reserved") == [str(expected * 4), "0"]
    events = await client_of(limits).hgetall(keys[4])
    assert {"warning:80", "warning:95", "exceeded:"} <= events.keys()
    assert len(events) == (4 if hard else 3)
    assert (
        float(await client_of(limits).hget(limits.rate_keys(item)[0], "tokens")) == 100 - expected
    )


async def test_combined_flush_reloads_once(limits: LimitService) -> None:
    item = admission(limits)
    assert await limits.initialize(item.context.tenant_id, item.period)
    await limits.redis.client.script_flush()
    result = await limits.combined(item, "reserve", 10, 10, 100)
    assert result and result[0] == "ok"
    count = limits.redis.counters["noscript_fallbacks"]
    item.id = str(uuid4())
    result = await limits.combined(item, "reserve", 10, 10, 100)
    assert result and result[0] == "ok"
    assert limits.redis.counters["noscript_fallbacks"] == count


async def test_retry_repair_survives_redis_failure(limits: LimitService) -> None:
    item = admission(limits)
    assert await limits.initialize(item.context.tenant_id, item.period)
    await limits.combined(item, "reserve", 10, 100)
    item.rate_reserved = item.budget_reserved = True
    limits.pending.append((item, 4, 4, 0))
    original = limits.budget

    async def unavailable(*args: Any, **kwargs: Any) -> Any:
        if args[1] == "adjust":
            return None
        return await original(*args, **kwargs)

    with (
        patch.object(BudgetRepository, "has_request", new=AsyncMock(return_value=True)),
        patch.object(BudgetRepository, "spend", new=AsyncMock(return_value=Decimal("0.00000004"))),
        patch.object(limits, "budget", new=unavailable),
    ):
        await limits.retry_pending()
    assert len(limits.pending) == 1
    with (
        patch.object(BudgetRepository, "has_request", new=AsyncMock(return_value=True)),
        patch.object(BudgetRepository, "spend", new=AsyncMock(return_value=Decimal("0.00000004"))),
    ):
        await limits.retry_pending()
    assert not limits.pending


@pytest.mark.parametrize("fail_open", [False, True])
def test_http_settlement_failure_is_after_delivery_and_repaired(
    phase5_client: TestClient, settings: Settings, auth: dict[str, str], fail_open: bool
) -> None:
    client = phase5_client
    identity = tenant_id(client, settings)
    assert (
        client.put(
            f"/admin/tenants/{identity}/budget",
            json={"monthly_budget": "100"},
            headers=admin(settings),
        ).status_code
        == 200
    )
    state = app_of(client).state
    settings.redis_fail_open = fail_open
    settings.redis_cooldown_seconds = 60
    registry = state.gateway.models
    registry.models = [
        model.model_copy(
            update={"input_price_per_1m": Decimal(1), "output_price_per_1m": Decimal(2)}
        )
        if model.name == BODY["model"]
        else model
        for model in registry.models
    ]
    batcher = state.redis.batcher
    original = batcher._send

    def fail_settlement(commands: Any) -> Any:
        if any(command.args[0] == "finish" for command in commands):
            raise RedisError("lost settlement")
        return original(commands)

    with patch.object(batcher, "_send", new=fail_settlement):
        response = client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert response.status_code == 200
    assert len(state.limits.pending) == 1
    metric = client.get("/admin/redis", headers=admin(settings)).json()["recent_requests"][-1]
    assert metric["by_phase"]["after_response"] == 1
    assert state.limits.counters["reconcile_failed"] == 1
    item = state.limits.pending[0][0]
    assert client.portal is not None
    client.portal.call(state.limits.retry_pending)
    assert not state.limits.pending
    result = client.portal.call(state.limits.reconcile, item)
    assert result["drift_units"] == 0
    assert result["database_units"] == result["redis_units"]
    assert result["database_units"] > 0


def test_stream_command_bound(
    phase5_client: TestClient, settings: Settings, auth: dict[str, str]
) -> None:
    client = phase5_client
    identity = tenant_id(client, settings)
    assert (
        client.put(
            f"/admin/tenants/{identity}/budget",
            json={"monthly_budget": "100"},
            headers=admin(settings),
        ).status_code
        == 200
    )
    response = client.post("/v1/chat/completions", json={**BODY, "stream": True}, headers=auth)
    assert response.status_code == 200 and "[DONE]" in response.text
    metric = client.get("/admin/redis", headers=admin(settings)).json()["recent_requests"][-1]
    assert metric["command_count"] == 2
    assert metric["by_phase"] == {"before_provider": 1, "after_provider": 1}


async def test_cancelled_settlement_and_retry_preserve_pending_work(limits: LimitService) -> None:
    item = admission(limits)
    assert await limits.initialize(item.context.tenant_id, item.period)
    await limits.combined(item, "reserve", 10, 100)
    item.rate_reserved = item.budget_reserved = True
    with patch.object(limits, "combined", new=AsyncMock(side_effect=asyncio.CancelledError)):
        with pytest.raises(asyncio.CancelledError):
            await limits.finish(item, 4, Decimal("0.00000004"))
        with pytest.raises(asyncio.CancelledError):
            await limits.retry_pending()
    assert limits.pending[0] == (item, 4, 4, 0)
    await limits.close()  # Pending work is reported at shutdown, never silently discarded.
    await limits.retry_pending()
    assert not limits.pending
    assert (
        await client_of(limits).hget(
            limits.budget_keys(item.context.tenant_id, item.period)[0], "spend"
        )
        == "4"
    )


async def test_retry_unlogged_charge_failure_is_requeued(limits: LimitService) -> None:
    item = admission(limits)
    assert await limits.initialize(item.context.tenant_id, item.period)
    await limits.combined(item, "reserve", 10, 100)
    item.rate_reserved = item.budget_reserved = True
    limits.pending.append((item, 4, 4, 0))
    with patch.object(limits, "budget", new=AsyncMock(return_value=None)):
        await limits.retry_pending()
    assert limits.pending[0][-1] == 1
    await limits.retry_pending()
    assert not limits.pending
    assert (
        await client_of(limits).hget(
            limits.budget_keys(item.context.tenant_id, item.period)[0], "spend"
        )
        == "4"
    )


async def test_retry_worker_recovers_from_exception_and_reschedules(limits: LimitService) -> None:
    item = admission(limits)
    limits.pending.append((item, 0, 0, 0))
    limits.settings.redis_cooldown_seconds = 0.001
    turns = 0
    recovered = asyncio.Event()

    async def recover() -> None:
        nonlocal turns
        turns += 1
        if turns == 1:
            raise RuntimeError("temporary writer failure")
        limits.pending.clear()
        recovered.set()

    with patch.object(limits, "retry_pending", new=recover):
        task = asyncio.create_task(limits._retry_loop())
        limits.retry_event.set()
        try:
            async with asyncio.timeout(2):
                await recovered.wait()
            assert turns == 2 and limits.counters["retry_worker_errors"] == 1
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_missing_counter_rebuild_failure_and_prewarm_failure(limits: LimitService) -> None:
    item = admission(limits)
    with (
        patch.object(limits.redis, "script", new=AsyncMock(return_value=["missing"])),
        patch.object(limits, "initialize", new=AsyncMock(return_value=False)),
    ):
        assert await limits.combined(item, "reserve", 10, 10) is None
    previous = limits.redis.counters["prewarm_errors"]
    with patch.object(limits.redis.batcher, "prewarm", new=AsyncMock(side_effect=ConnectionError)):
        await limits.redis.prewarm()
    assert limits.redis.counters["prewarm_errors"] == previous + 1


async def test_direct_gateway_accounting_and_suppressed_rejection(limits: LimitService) -> None:
    context = admission(limits).context
    writer = UsageLogger(limits.sessions, limits.settings)
    body = ChatRequest(**BODY)
    accounting = RequestAccounting(writer, context, uuid4(), body)
    gateway = Gateway(limits.models, {}, limits.settings)
    gateway.limits = limits
    with (
        patch.object(
            limits, "admit", new=AsyncMock(side_effect=GatewayError(429, "limit", "rate_limited"))
        ),
        patch.object(limits, "sample_rejection", return_value=False),
    ):
        with pytest.raises(GatewayError):
            await gateway.complete(body, context=context, accounting=accounting)
    assert accounting.finished and writer.queue.empty()


def test_unexpected_error_response_precedes_settlement(
    phase5_client: TestClient, settings: Settings, auth: dict[str, str]
) -> None:
    client = phase5_client
    identity = tenant_id(client, settings)
    assert (
        client.put(
            f"/admin/tenants/{identity}/budget",
            json={"monthly_budget": "100"},
            headers=admin(settings),
        ).status_code
        == 200
    )
    gateway = app_of(client).state.gateway
    original = gateway.complete

    async def fail_after_provider(*args: Any, **kwargs: Any) -> None:
        await original(*args, **kwargs)
        raise RuntimeError("unexpected response failure")

    with patch.object(gateway, "complete", new=fail_after_provider):
        response = client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert response.status_code == 500
    metric = client.get("/admin/redis", headers=admin(settings)).json()["recent_requests"][-1]
    assert metric["request_id"] == response.headers["X-Gateway-Request-ID"]
    assert metric["status"] == 500 and metric["completed"]
    assert metric["by_phase"] == {"before_provider": 1, "after_response": 1}
