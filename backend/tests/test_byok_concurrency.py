import asyncio
import os
import time
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import Request
from pydantic import SecretStr
from redis.asyncio.connection import Connection
from redis.exceptions import ConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.core.auth import AuthContext
from app.core.config import Settings
from app.core.errors import GatewayError
from app.services.byok_gateway import reserve_concurrency
from app.services.byok_policy import WorkspacePolicy
from app.services.redis_runtime import RedisRuntime


def runtime_settings() -> Settings:
    return Settings(
        redis_url=SecretStr(os.getenv("TEST_REDIS_URL", "redis://127.0.0.1:56379/1")),
        redis_prefix="lease-test-" + uuid4().hex,
        redis_pool_size=1,
        redis_command_timeout=0.5,
        redis_connect_timeout=0.5,
        byok_max_concurrent=1,
    )


def request_for(runtime: RedisRuntime, *, started: float | None = None) -> Request:
    return Request(
        {
            "type": "http",
            "app": SimpleNamespace(state=SimpleNamespace(redis=runtime)),
            "state": {
                "gateway_request_id": uuid4(),
                "gateway_started_at": started or time.perf_counter(),
            },
        }
    )


def test_semantic_capability_is_platform_wide_and_legacy_policy_is_ignored() -> None:
    settings = Settings()
    assert (
        WorkspacePolicy(byok_semantic_serving_enabled=False)
        .restrict(settings)
        .byok_semantic_serving_enabled
    )
    settings.byok_semantic_serving_enabled = False
    assert (
        not WorkspacePolicy(byok_semantic_serving_enabled=True)
        .restrict(settings)
        .byok_semantic_serving_enabled
    )


async def test_lease_reconnect_pool_exhaustion_and_lost_reply() -> None:
    settings = runtime_settings()
    runtime = RedisRuntime(settings)
    context = AuthContext(uuid4(), "fixture", uuid4(), None, credential_mode="byok")
    key = f"{settings.redis_prefix}:{{{context.tenant_id}}}:byok:concurrent"
    try:
        # Occupy the entire async pool; concurrency and accounting share the separate I/O worker.
        acquire = cast(Callable[[], Awaitable[Connection]], runtime.pool.get_connection)
        held = await acquire()
        try:
            assert await runtime.call(runtime.client.ping) is None
            original = runtime.batcher.execute_command

            async def lost_reply(*args: Any) -> Any:
                result = await original(*args)
                if runtime.counters["lease_retries"] == 0:
                    raise RedisTimeoutError("simulated lost response after Redis committed")
                return result

            first = request_for(runtime)
            with patch.object(runtime.batcher, "execute_command", new=lost_reply):
                await reserve_concurrency(first, context, settings)
            assert runtime.counters["lease_retries"] == 1
            rejected = request_for(runtime)
            with pytest.raises(GatewayError) as error:
                await reserve_concurrency(rejected, context, settings)
            assert error.value.status == 429 and rejected.state.byok_slot is None
        finally:
            await runtime.pool.release(held)
        assert await runtime.client.zcard(key) == 1
        # Kill only this fixture's worker socket. Redis reopens it on the next operation.
        worker_id = await runtime.batcher.execute_command("CLIENT", "ID")
        command = cast(Callable[..., Awaitable[Any]], runtime.client.execute_command)
        assert await command("CLIENT", "KILL", "ID", worker_id) == 1
        assert await runtime.lease_command("ZREM", *first.state.byok_slot) == 1
        assert await runtime.batcher.execute_command("CLIENT", "ID") != worker_id
        # Expired leases are removed atomically before the capacity check.
        await runtime.client.zadd(key, {"expired": time.time() - 10})
        next_request = request_for(runtime)
        await reserve_concurrency(next_request, context, settings)
        assert await runtime.client.zcard(key) == 1
        assert await runtime.lease_command("ZREM", *next_request.state.byok_slot) == 1
        assert await runtime.client.exists(key) == 0
    finally:
        await runtime.client.delete(key)
        await runtime.close()


@pytest.mark.parametrize("fail_open", [True, False])
async def test_lease_outage_fails_closed_and_recovers(fail_open: bool) -> None:
    settings = runtime_settings()
    settings.redis_fail_open = fail_open
    settings.redis_error_threshold = 1
    runtime = RedisRuntime(settings)
    context = AuthContext(uuid4(), "fixture", uuid4(), None, credential_mode="byok")
    request = request_for(runtime)
    key = f"{settings.redis_prefix}:{{{context.tenant_id}}}:byok:concurrent"
    try:
        with patch.object(
            runtime.batcher, "execute_command", new=AsyncMock(side_effect=ConnectionError)
        ) as failed:
            with pytest.raises(GatewayError) as error:
                await reserve_concurrency(request, context, settings)
            assert error.value.status == 503 and error.value.code == "redis_unavailable"
            assert failed.await_count == 2
        assert request.state.byok_slot == (key, str(request.state.gateway_request_id))
        # Cleanup probes even if the failure guard is open; an acknowledged command restores health.
        assert await runtime.lease_command("ZREM", *request.state.byok_slot) == 0
        assert runtime.connected and runtime.blocked_until == 0
        await reserve_concurrency(request, context, settings)
        assert await runtime.lease_command("ZREM", *request.state.byok_slot) == 1
    finally:
        await runtime.client.delete(key)
        await runtime.close()


async def test_lease_queue_respects_remaining_request_deadline() -> None:
    settings = runtime_settings()
    runtime = RedisRuntime(settings)
    context = AuthContext(uuid4(), "fixture", uuid4(), None, credential_mode="byok")
    request = request_for(runtime, started=time.perf_counter() - settings.request_deadline_seconds)
    try:

        async def pending(*args: Any) -> None:
            await asyncio.sleep(1)

        with patch.object(runtime, "lease_command", new=pending):
            # A pending acquisition cannot outlive the entire gateway request deadline.
            with pytest.raises(GatewayError) as error:
                await reserve_concurrency(request, context, settings)
        assert error.value.status == 504
        assert request.state.byok_slot is not None
    finally:
        await runtime.close()
