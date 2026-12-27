import asyncio
from contextlib import aclosing
from typing import Any
from uuid import uuid4

import pytest
from test_executor import FakeTime, models

from app.core.auth import AuthContext
from app.core.config import Settings
from app.providers.errors import (
    ProviderCircuitOpen,
    ProviderError,
    ProviderFirstChunkTimeout,
    ProviderUnavailable,
    RequestDeadlineExceeded,
)
from app.providers.mock import MockProvider
from app.registry.models import Deployment, ModelEntry
from app.schemas.chat import ChatRequest
from app.services.executor import ExecutionReport, Executor
from app.services.health import HealthConfig, InMemoryHealthStore, Outcome

CHAT = ChatRequest.model_validate(
    {"model": "mock-echo", "messages": [{"role": "user", "content": "hi"}]}
)


def setup(**options: Any) -> tuple[FakeTime, InMemoryHealthStore, Executor, ModelEntry]:
    fake = FakeTime()
    config = Settings(retry_base_delay_ms=0, retry_max_delay_ms=0, **options)
    store = InMemoryHealthStore(config.health, fake.clock)
    deployment = Deployment(id="a", provider="mock", upstream_model="echo", max_concurrency=1)
    model = models()[0].model_copy(update={"deployments": [deployment]})
    target = model.target(deployment)
    ex = Executor(
        {"mock": MockProvider()},
        config,
        health=store,
        clock=fake.clock,
        sleep=fake.sleep,
        uniform=lambda a, b: b,
        wait=fake.wait,
    )
    return fake, store, ex, target


async def consume(
    ex: Executor, target: ModelEntry, report: ExecutionReport, *, failure: str | None = None
) -> list[Any]:
    return [r async for r in ex.execute(CHAT, [target], report, mock_failure=failure)]


@pytest.mark.parametrize("stream", [False, True])
async def test_forced_success_and_stream_failure(stream: bool) -> None:
    _, store, ex, target = setup(health=HealthConfig(consecutive_failures=1))
    lease = await store.acquire("a", 1)
    assert lease
    await store.release(lease, Outcome(error="provider_error"))
    report = ExecutionReport()
    assert [
        r async for r in ex.execute(CHAT.model_copy(update={"stream": stream}), [target], report)
    ]
    assert (await store.snapshot("a"))["transition_counters"]["last_resort"] == 1
    assert (await store.snapshot("a"))["in_flight"] == 0
    await store.override("a", "enable")
    lease = await store.acquire("a", 1)
    assert lease
    await store.release(lease, Outcome(error="provider_error"))
    with pytest.raises(ProviderError) as caught:
        _ = [
            r
            async for r in ex.execute(
                CHAT.model_copy(update={"stream": True}),
                [target],
                ExecutionReport(),
                mock_failure="malformed_stream",
            )
        ]
    assert caught.value.code == "provider_error"
    assert (await store.snapshot("a"))["in_flight"] == 0


async def test_saturation_bounded_wait_and_release() -> None:
    fake, store, ex, target = setup()
    lease = await store.acquire("a", 1)
    assert lease
    with pytest.raises(ProviderUnavailable) as caught:
        await consume(ex, target, ExecutionReport())
    assert caught.value.status_code == 503
    assert sum(fake.sleeps) == pytest.approx(0.1)
    assert (await store.snapshot("a"))["in_flight"] == 1
    await store.release(lease, Outcome())
    lease = await store.acquire("a", 1)
    assert lease

    async def free(seconds: float) -> None:
        await fake.sleep(seconds)
        assert lease is not None
        await store.release(lease, Outcome())

    ex.sleep = free
    assert await consume(ex, target, ExecutionReport())
    assert (await store.snapshot("a"))["in_flight"] == 0


async def test_deadline_during_forced_admission() -> None:
    _, store, ex, target = setup(request_deadline_seconds=0.05)
    lease = await store.acquire("a", 1)
    assert lease
    with pytest.raises(RequestDeadlineExceeded):
        await consume(ex, target, ExecutionReport())
    await store.release(lease, Outcome())
    assert (await store.snapshot("a"))["in_flight"] == 0


@pytest.mark.parametrize("mode", ["legacy", "disabled", "permission", "context", "manual"])
async def test_last_resort_never_bypasses_preflight(mode: str) -> None:
    _, store, ex, target = setup(health=HealthConfig(consecutive_failures=1))
    broken = target.model_copy(update={"upstream_model": "echo:unavailable"})
    other = broken.model_copy(update={"deployment_id": None})
    context = None
    if mode == "disabled":
        other = other.model_copy(update={"enabled": False})
    elif mode == "permission":
        context = AuthContext(uuid4(), "test", uuid4(), ("mock-echo",))
        other = target.model_copy(update={"name": "denied"})
    elif mode == "context":
        other = target.model_copy(update={"context_window": 1})
    elif mode == "manual":
        await store.override("a", "disable")
        other = target
    with pytest.raises(ProviderError):
        _ = [r async for r in ex.execute(CHAT, [broken, other], ExecutionReport(), context=context)]
    assert (await store.snapshot("a"))["in_flight"] == 0


async def test_backoff_budget_admission() -> None:
    fake, store, ex, target = setup(request_deadline_seconds=0.02)
    ex.settings.retry_base_delay_ms = ex.settings.retry_max_delay_ms = 100
    with pytest.raises(ProviderError):
        await consume(ex, target, ExecutionReport(), failure="unavailable")
    assert fake.sleeps == []
    ex.settings.request_deadline_seconds = 1

    async def oversleep(seconds: float) -> None:
        fake.now += 2

    ex.sleep = oversleep
    with pytest.raises(RequestDeadlineExceeded):
        await consume(ex, target, ExecutionReport(), failure="unavailable")
    assert (await store.snapshot("a"))["in_flight"] == 0


async def test_many_cancelled_attempts_no_leak() -> None:
    _, store, ex, target = setup()
    ex.providers["mock"] = MockProvider(10000)
    tasks = [asyncio.create_task(consume(ex, target, ExecutionReport())) for _ in range(100)]
    for _ in range(10):
        await asyncio.sleep(0)
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    assert (await store.snapshot("a"))["in_flight"] == 0
    # Closing a stream while suspended at a yielded chunk also releases its slot.
    ex.providers["mock"] = MockProvider()
    async with aclosing(
        ex.execute(CHAT.model_copy(update={"stream": True}), [target], ExecutionReport())
    ) as stream:
        await anext(stream)
    assert (await store.snapshot("a"))["in_flight"] == 0


async def test_half_open_busy_request_waits_without_extra_probe() -> None:
    fake, store, ex, target = setup(health=HealthConfig(consecutive_failures=1))
    lease = await store.acquire("a", None)
    assert lease
    await store.release(lease, Outcome(error="provider_error"))
    fake.now = 10
    probe = await store.acquire("a", None)
    assert probe
    # No capacity limit: admission is blocked specifically by the probe limit.
    unlimited = target.model_copy(
        update={"deployments": [target.routes()[0].model_copy(update={"max_concurrency": None})]}
    )
    with pytest.raises(ProviderUnavailable) as caught:
        await consume(ex, unlimited, ExecutionReport())
    assert caught.value.status_code == 503
    assert (await store.snapshot("a"))["probes"] == 1
    await store.release(probe, Outcome())


async def test_real_byok_first_chunk_timeout_preserves_error_and_respects_cooldown() -> None:
    fake, store, ex, target = setup(
        health=HealthConfig(consecutive_failures=1), first_chunk_timeout_seconds=45
    )
    context = AuthContext(uuid4(), "test", uuid4(), (target.name,), credential_mode="byok")
    fake.timeout_calls = {1}
    chat = CHAT.model_copy(update={"stream": True})
    report = ExecutionReport()
    with pytest.raises(ProviderFirstChunkTimeout):
        _ = [item async for item in ex.execute(chat, [target], report, context=context)]
    assert fake.now == 45
    assert report.total_attempts == 1
    assert report.attempts[0].http_status is None
    assert report.attempts[0].error_type == "provider_first_chunk_timeout"
    assert report.all_deployments_open
    assert (await store.snapshot("a"))["circuit_state"] == "OPEN"
    blocked = ExecutionReport()
    with pytest.raises(ProviderCircuitOpen):
        _ = [item async for item in ex.execute(chat, [target], blocked, context=context)]
    assert blocked.total_attempts == 0
    assert blocked.all_deployments_open
    assert (await store.snapshot("a"))["transition_counters"].get("last_resort", 0) == 0
    fake.now += 10
    assert [item async for item in ex.execute(chat, [target], ExecutionReport(), context=context)]
    assert (await store.snapshot("a"))["in_flight"] == 0


async def test_real_byok_transient_retry_uses_bounded_exponential_jitter() -> None:
    fake, _, ex, target = setup(health=HealthConfig(consecutive_failures=99))
    ex.settings.retry_base_delay_ms = 1000
    ex.settings.retry_max_delay_ms = 8000
    ex.uniform = lambda low, high: low
    context = AuthContext(uuid4(), "test", uuid4(), (target.name,), credential_mode="byok")
    report = ExecutionReport()
    with pytest.raises(ProviderUnavailable):
        _ = [
            item
            async for item in ex.execute(
                CHAT, [target], report, context=context, mock_failure="unavailable"
            )
        ]
    assert fake.sleeps == [0.5, 1.0]
    assert [attempt.backoff_ms_before for attempt in report.attempts] == [None, 500, 1000]


async def test_real_byok_saturated_connection_never_forces_billable_attempt() -> None:
    fake, store, ex, target = setup()
    lease = await store.acquire("a", 1)
    assert lease is not None
    context = AuthContext(uuid4(), "test", uuid4(), (target.name,), credential_mode="byok")
    report = ExecutionReport()
    try:
        with pytest.raises(ProviderUnavailable):
            _ = [item async for item in ex.execute(CHAT, [target], report, context=context)]
        assert report.total_attempts == 0
        assert not report.all_deployments_open
        assert not fake.sleeps
    finally:
        await store.release(lease, Outcome())


@pytest.mark.parametrize("stream", [True, False])
async def test_byok_fallback_reserves_deadline(stream: bool) -> None:
    fake, store, ex, target = setup(first_chunk_timeout_seconds=45)
    deployment = Deployment(id="b", provider="mock", upstream_model="echo", max_concurrency=1)
    alternate = target.model_copy(update={"name": "alternate", "deployments": [deployment]}).target(
        deployment
    )
    context = AuthContext(
        uuid4(), "test", uuid4(), (target.name, alternate.name), credential_mode="byok"
    )
    fake.timeout_calls = {1}
    report = ExecutionReport(budget_seconds=60)
    result = [
        item
        async for item in ex.execute(
            CHAT.model_copy(update={"stream": stream}), [target, alternate], report, context=context
        )
    ]
    assert result and report.fallback_used
    assert report.total_attempts == 2
    assert report.attempts[0].latency_ms == (5000 if stream else 12000)
    assert report.attempts[1].status == "success"
    assert (await store.snapshot("a"))["in_flight"] == 0


async def test_byok_fallback_preflight_and_retry_after() -> None:
    fake, store, ex, target = setup(health=HealthConfig(enabled=False), retry_after_max_seconds=1)
    context = AuthContext(uuid4(), "test", uuid4(), None, credential_mode="byok")
    deployment = Deployment(id="b", provider="mock", upstream_model="echo", max_concurrency=1)
    alternate = target.model_copy(update={"name": "alternate", "deployments": [deployment]}).target(
        deployment
    )
    await store.override("b", "disable")
    assert not await ex.healthy_alternative(CHAT, target, [alternate], context, set())
    assert not await ex.healthy_alternative(CHAT, target, [alternate], None, set())
    report = ExecutionReport()
    with pytest.raises(ProviderError):
        _ = [
            item
            async for item in ex.execute(
                CHAT, [target], report, context=context, mock_failure="retry_after_2"
            )
        ]
    assert report.total_attempts == 1 and not fake.sleeps
    primary = target.model_copy(update={"tier": "powerful"})
    lower = alternate.model_copy(update={"tier": "small"})
    report = ExecutionReport()
    with pytest.raises(ProviderError):
        _ = [
            item
            async for item in ex.execute(
                CHAT.model_copy(update={"model": "auto"}),
                [primary, lower],
                report,
                context=context,
                mock_failure="unavailable",
            )
        ]
    assert (lower.name, "capability_or_quality") in report.skipped
