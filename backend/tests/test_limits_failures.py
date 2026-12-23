import asyncio
import time
from collections.abc import Awaitable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from redis.exceptions import ConnectionError, TimeoutError
from sqlalchemy import select
from test_api import BODY
from test_limits import admin, admission, limits, tenant_id
from test_tenants import app_of

from app.core.config import Settings
from app.core.errors import GatewayError
from app.db.models import Tenant
from app.main import create_app
from app.repositories.budgets import BudgetRepository
from app.schemas.chat import ChatRequest
from app.services.auth import Authenticator
from app.services.invalidation import AuthInvalidation
from app.services.limits import Admission, LimitService
from app.services.redis_runtime import RedisRuntime
from app.services.usage_logger import UsageLogger

__all__ = ["limits"]


async def test_budget_redis_failure_and_busy_rebuild(limits: LimitService) -> None:
    item = admission(limits)
    with patch.object(limits.redis, "script", new=AsyncMock(return_value=None)):
        assert not await limits.initialize(item.context.tenant_id, item.period)
        assert await limits.budget(item, "reserve", 10) is None
        with pytest.raises(GatewayError, match="unavailable"):
            await limits.reconcile(item)
        admitted = await limits.admit(item.context, ChatRequest(**BODY), "mock-echo", uuid4())
        assert not admitted.budget_reserved and not admitted.rate_reserved
        assert limits.counters["skipped_budget_accounting"] == 1
    key = limits.budget_keys(item.context.tenant_id, item.period)[0]
    await limits.redis.client.set(key + ":lock", "other-worker", ex=30)
    with pytest.raises(GatewayError, match="busy"):
        await limits.initialize(item.context.tenant_id, item.period)


async def test_counter_evicted_between_acquisition_and_script(limits: LimitService) -> None:
    item = admission(limits)
    original = limits.initialize
    erased = False

    async def racing(*args: Any) -> bool:
        nonlocal erased
        result = await original(*args)
        if not erased:
            erased = True
            await limits.redis.client.delete(
                limits.budget_keys(item.context.tenant_id, item.period)[0]
            )
        return result

    with patch.object(limits, "initialize", new=racing):
        result = await limits.budget(item, "reserve", 10)
    assert result is not None and result[2] == "10"


@pytest.mark.parametrize("replace_owner", [False, True])
async def test_cancelled_budget_rebuild_releases_only_owned_lease(
    limits: LimitService, replace_owner: bool
) -> None:
    item = admission(limits)
    tenant = item.context.tenant_id
    lock = limits.budget_keys(tenant, item.period)[0] + ":lock"
    started = asyncio.Event()

    async def blocked_spend(*args: Any) -> Decimal:
        started.set()
        await asyncio.Future[None]()
        return Decimal(0)

    with patch.object(BudgetRepository, "spend", new=blocked_spend):
        task = asyncio.create_task(limits.initialize(tenant, item.period))
        await asyncio.wait_for(started.wait(), 2)
        assert await limits.redis.client.get(lock)
        if replace_owner:
            await limits.redis.client.set(lock, "successor", ex=30)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    assert await limits.redis.client.get(lock) == ("successor" if replace_owner else None)
    if replace_owner:
        await limits.redis.client.delete(lock)
    assert await limits.initialize(tenant, item.period)


async def test_budget_rebuild_release_failure_preserves_unavailable_result(
    limits: LimitService,
) -> None:
    item = admission(limits)
    script = AsyncMock(side_effect=[1, None, GatewayError(503, "unavailable", "redis_unavailable")])
    with patch.object(limits.redis, "script", new=script):
        assert not await limits.initialize(item.context.tenant_id, item.period)
    assert script.await_args_list[-1].args[0] == "release_rebuild"
    assert limits.counters["rebuild_release_failed"] == 1


@pytest.mark.parametrize("fail_open", [False, True])
async def test_lost_rebuild_acquire_reply_releases_owned_lease(
    limits: LimitService, fail_open: bool
) -> None:
    limits.settings.redis_fail_open = fail_open
    item = admission(limits)
    tenant = item.context.tenant_id
    lock = limits.budget_keys(tenant, item.period)[0] + ":lock"
    original = limits.redis.script

    async def lose_reply(name: str, keys: list[str], args: list[str | int]) -> object:
        result = await original(name, keys, args)
        if name == "acquire":
            assert result == 1 and await limits.redis.client.get(lock) == args[0]
            if fail_open:
                return None
            raise GatewayError(503, "Redis accounting is unavailable.", "redis_unavailable")
        return result

    with patch.object(limits.redis, "script", new=lose_reply):
        if fail_open:
            assert not await limits.initialize(tenant, item.period)
        else:
            with pytest.raises(GatewayError, match="Redis accounting is unavailable"):
                await limits.initialize(tenant, item.period)
    assert await limits.redis.client.get(lock) is None
    assert await limits.initialize(tenant, item.period)


async def test_admission_requires_accounting_result_in_fail_closed_mode(
    limits: LimitService,
) -> None:
    limits.settings.redis_fail_open = False
    item = admission(limits)
    with (
        patch.object(limits.redis, "script", new=AsyncMock(return_value=["missing"])),
        patch.object(limits, "initialize", new=AsyncMock(return_value=True)),
        pytest.raises(GatewayError, match="Redis accounting is unavailable") as failure,
    ):
        await limits.admit(item.context, ChatRequest(**BODY), "mock-echo", uuid4())
    assert failure.value.status == 503
    assert failure.value.code == "redis_unavailable"
    assert limits.counters["skipped_budget_accounting"] == 0


async def test_lost_reservation_reply_fails_closed_and_budget_hold_expires(
    limits: LimitService,
) -> None:
    limits.settings.redis_fail_open = False
    item = admission(limits, key_rpm=100, key_tpm=100_000)
    request_id = uuid4()
    item.id = str(request_id)
    original = limits.redis.script

    async def lose_reply(name: str, keys: list[str], args: list[str | int]) -> object:
        result = await original(name, keys, args)
        if name == "combined" and args[0] == "reserve" and result != ["missing"]:
            raise GatewayError(503, "Redis accounting is unavailable.", "redis_unavailable")
        return result

    with (
        patch.object(limits.redis, "script", new=lose_reply),
        pytest.raises(GatewayError) as failure,
    ):
        await limits.admit(
            item.context, ChatRequest(**BODY), "mock-echo", request_id, created_at=item.period
        )
    assert failure.value.status == 503
    assert failure.value.code == "redis_unavailable"
    client = limits.redis.client
    counter, reservations, expiry, *_ = limits.budget_keys(item.context.tenant_id, item.period)
    rate_hold = limits.rate_keys(item)[4]
    assert 0 < await client.ttl(rate_hold) <= limits.settings.reservation_ttl_seconds
    assert await cast(Awaitable[str | None], client.hget(reservations, item.id)) is not None
    expiry_seconds = await client.zscore(expiry, item.id)
    assert expiry_seconds is not None
    assert await original("reap", [counter, reservations, expiry], [str(expiry_seconds)]) == 1
    assert await cast(Awaitable[str | None], client.hget(reservations, item.id)) is None
    counter_values = await cast(Awaitable[dict[str, str]], client.hgetall(counter))
    assert counter_values["reserved"] == counter_values["spend"] == "0"


@pytest.mark.parametrize(
    ("fault", "budgeted"),
    [
        ("undelivered", True),
        ("before_commit", True),
        ("lost_reply", True),
        ("lost_reply", False),
        ("pool", True),
        ("deadline", True),
        ("cancelled", True),
    ],
)
async def test_admission_fault_replay_across_independent_pools(
    limits: LimitService, fault: str, budgeted: bool
) -> None:
    limits.settings.redis_fail_open = False
    item = admission(limits, key_rpm=1, key_tpm=100_000, tenant_rpm=1, tenant_tpm=100_000)
    if not budgeted:
        item.context = replace(item.context, monthly_budget=None)
    request_id = uuid4()
    item.id = str(request_id)
    chat = ChatRequest(**BODY)
    item.tokens, item.estimated_cost = limits.estimate(chat, item.context, "mock-echo")
    if budgeted:
        assert await limits.initialize(item.context.tenant_id, item.period)
    redis = limits.redis
    send = redis.batcher.execute
    redis_client = redis.client
    budget_keys = limits.budget_keys(item.context.tenant_id, item.period)
    rate_keys = limits.rate_keys(item)
    committed = asyncio.Event()

    async def inject(sha: str, keys: list[str], args: list[str | int]) -> object:
        if fault == "undelivered":
            raise ConnectionError("disconnected before write")
        if fault == "pool":
            pool = redis.batcher.pool
            connection = await asyncio.to_thread(pool.get_connection)
            try:
                return await send(sha, keys, args)
            finally:
                pool.release(connection)
        if fault == "deadline":
            raise TimeoutError("transport deadline expired")
        if fault == "before_commit":
            rejected = "return redis.error_reply('ERR admission refused before writes')"
            return await cast(Awaitable[object], redis_client.eval(rejected, 0))
        await send(sha, keys, args)
        committed.set()
        if fault == "cancelled":
            await asyncio.Future[None]()
        raise ConnectionError("reply lost after writes")

    async def reserve(service: LimitService) -> Admission:
        return await service.admit(
            item.context, chat, "mock-echo", request_id, created_at=item.period
        )

    with patch.object(redis.batcher, "execute", new=inject):
        if fault == "cancelled":
            task = asyncio.create_task(reserve(limits))
            await asyncio.wait_for(committed.wait(), 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(GatewayError) as failure:
                await reserve(limits)
            assert (failure.value.status, failure.value.code) == (503, "redis_unavailable")
            kind = {
                "before_commit": "script",
                "deadline": "timeout",
            }.get(fault, "connection")
            assert redis.counters[f"errors:{kind}"] == 1

    assert bool(await redis_client.exists(rate_keys[4])) == committed.is_set()
    held_budget = await cast(Awaitable[int], redis_client.hlen(budget_keys[1]))
    assert held_budget == int(budgeted and committed.is_set())
    held_rate = [await cast(Awaitable[Any], redis_client.hgetall(key)) for key in rate_keys[:4]]
    other_redis = RedisRuntime(limits.settings)
    other = LimitService(other_redis, limits.sessions, limits.settings, limits.models)
    try:
        await other.start()
        await other.close()
        admitted = await reserve(other)
        assert admitted.rate_reserved and admitted.budget_reserved == budgeted
        assert await redis_client.get(rate_keys[4]) == str(item.tokens)
        actual_rate = [
            await cast(Awaitable[Any], redis_client.hgetall(key)) for key in rate_keys[:4]
        ]
        if committed.is_set():
            assert actual_rate == held_rate
        assert await cast(Awaitable[int], redis_client.hlen(budget_keys[1])) == int(budgeted)
        if budgeted:
            reserved = await cast(Awaitable[str], redis_client.hget(budget_keys[0], "reserved"))
            assert reserved == str(item.estimated_cost)
        for worker in (other, limits):
            await worker.finish(admitted, item.tokens, Decimal("0.00001000"))
        counter = await cast(Awaitable[dict[str, str]], redis_client.hgetall(budget_keys[0]))
        if budgeted:
            assert counter["reserved"] == "0" and counter["spend"] == "1000"
        else:
            assert not counter
        with pytest.raises(GatewayError, match="already been settled"):
            await reserve(other)
    finally:
        await other.close()
        await other_redis.close()


async def test_reconcile_failure_keeps_served_response(limits: LimitService) -> None:
    item = admission(limits)
    item.rate_reserved = True
    with patch.object(
        limits,
        "combined",
        new=AsyncMock(side_effect=GatewayError(503, "down", "redis_unavailable")),
    ):
        await limits.finish(item, 4, Decimal("0.01"))
    assert limits.counters["reconcile_failed"] == 1


async def test_maintenance_and_database_failure(limits: LimitService) -> None:
    async with limits.sessions.begin() as session:
        tenant = (await session.scalars(select(Tenant))).one()
        tenant.monthly_budget = Decimal("1")
    original_sleep = asyncio.sleep
    turns = 0

    async def stop_after_two(seconds: float) -> None:
        nonlocal turns
        if seconds == limits.settings.reservation_reaper_interval:
            turns += 1
            if turns == 2:
                raise asyncio.CancelledError
        await original_sleep(0)

    with patch("app.services.limits.asyncio.sleep", new=stop_after_two):
        with pytest.raises(asyncio.CancelledError):
            await limits._maintenance()
    assert limits.counters["rebuilds"] == 1
    with (
        patch.object(BudgetRepository, "tenants", new=AsyncMock(side_effect=RuntimeError())),
        patch(
            "app.services.limits.asyncio.sleep", new=AsyncMock(side_effect=asyncio.CancelledError)
        ),
    ):
        with pytest.raises(asyncio.CancelledError):
            await limits._maintenance()


async def test_fail_closed_startup_and_readiness(limits: LimitService) -> None:
    runtime = limits.redis
    runtime.settings.redis_fail_open = False
    with patch.object(runtime.client, "ping", new=AsyncMock(side_effect=ConnectionError())):
        assert not await runtime.ready()
    with patch.object(
        runtime, "load", new=AsyncMock(side_effect=GatewayError(503, "down", "down"))
    ):
        await limits.start()
        await limits.close()
    with patch.object(runtime.pool, "aclose", new=AsyncMock(side_effect=ConnectionError())):
        await runtime.close()
    assert runtime.counters["close_errors"] == 1


async def test_invalidation_outage_remains_best_effort(limits: LimitService) -> None:
    writer = UsageLogger(limits.sessions, limits.settings)
    auth = Authenticator(limits.sessions, limits.settings, writer)
    invalidation = AuthInvalidation(limits.redis, auth)
    with patch.object(
        limits.redis, "call", new=AsyncMock(side_effect=GatewayError(503, "down", "down"))
    ):
        await invalidation.invalidate(key_id=uuid4())
    # Force a reconnect cycle, then cancel during cooldown.
    with (
        patch.object(limits.redis.client, "pubsub", side_effect=ConnectionError()),
        patch(
            "app.services.invalidation.asyncio.sleep",
            new=AsyncMock(side_effect=asyncio.CancelledError),
        ),
    ):
        with pytest.raises(asyncio.CancelledError):
            await invalidation.listen()
    assert limits.redis.counters["pubsub_errors"] == 1
    invalidation.stopping = True
    with patch.object(limits.redis.client, "pubsub", side_effect=ConnectionError()):
        await invalidation.listen()


def test_bounded_rejection_sampler_and_burst_settings(limits: LimitService) -> None:
    limits.settings.auth_cache_max_entries = 1
    now = datetime.now(UTC)
    key = uuid4()
    assert limits.sample_rejection(key, now)
    assert limits.sample_rejection(uuid4(), now)
    assert limits.sample_rejection(key, now + timedelta(minutes=1))
    limits.settings.default_rpm_burst = 3
    limits.settings.default_tpm_burst = 100
    assert limits.capacity(1, 0) == 3 and limits.capacity(1, 1) == 100


@pytest.mark.parametrize("fail_open", [True, False])
def test_redis_down_at_application_startup(
    settings: Settings, auth: dict[str, str], fail_open: bool
) -> None:
    settings.redis_url = SecretStr("redis://127.0.0.1:1/0")
    settings.redis_fail_open = fail_open
    settings.default_rpm = 1
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        ready = client.get("/readyz")
        assert ready.status_code == (200 if fail_open else 503)
        assert ready.json()["status"] == ("degraded" if fail_open else "not_ready")
        assert not ready.json()["redis"]["connected"]
        response = client.post("/v1/chat/completions", json=BODY, headers=auth)
        assert response.status_code == (200 if fail_open else 503)


@pytest.mark.parametrize("fail_open", [True, False])
def test_slow_redis_http_is_bounded_and_guarded(
    client: TestClient,
    settings: Settings,
    auth: dict[str, str],
    fail_open: bool,
) -> None:
    identity = tenant_id(client, settings)
    client.put(
        f"/admin/tenants/{identity}/budget", json={"monthly_budget": "1"}, headers=admin(settings)
    )
    assert client.get("/v1/models", headers=auth).status_code == 200
    state = app_of(client).state
    settings.redis_fail_open = fail_open
    settings.redis_command_timeout = 0.025
    settings.redis_cooldown_seconds = 60
    state.redis.errors = 0
    state.redis.blocked_until = 0

    def slow(*args: Any, **kwargs: Any) -> object:
        # Simulate the socket's own 25 ms deadline in the isolated I/O worker.
        time.sleep(0.025)
        raise TimeoutError

    delayed = Mock(side_effect=slow)
    with patch("redis.client.Pipeline.execute", new=delayed):
        for _ in range(10):
            result = client.post("/v1/chat/completions", json=BODY, headers=auth)
            assert result.status_code == (200 if fail_open else 503)
    assert delayed.call_count == (3 if fail_open else 10)
    if fail_open:
        assert state.limits.counters["skipped_budget_accounting"] == 10
