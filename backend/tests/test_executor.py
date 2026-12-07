import asyncio
from collections.abc import Awaitable
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_api import BODY

from app.core.auth import AuthContext
from app.core.config import Settings
from app.providers.base import ProviderRequest
from app.providers.errors import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderError,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
    RequestDeadlineExceeded,
    parse_retry_after,
)
from app.providers.mock import MockProvider
from app.registry.models import ModelEntry, ModelRegistry
from app.schemas.chat import ChatRequest, NormalizedResponse
from app.services.executor import ExecutionReport, Executor, StaticFallbackSelector


class FakeTime:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []
        self.waits = 0
        self.timeout_calls: set[int] = set()

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    async def wait(self, value: Awaitable[Any], seconds: float) -> Any:
        self.waits += 1
        if self.waits in self.timeout_calls:
            task = asyncio.ensure_future(value)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.now += seconds
            raise TimeoutError()
        return await value


def models() -> list[ModelEntry]:
    primary = ModelRegistry.load(Path("models.yaml")).models[0]
    return [primary, primary.model_copy(update={"name": "backup", "upstream_model": "backup"})]


def executor(fake: FakeTime, **options: Any) -> Executor:
    return Executor(
        {"mock": MockProvider()},
        Settings(**options),
        clock=fake.clock,
        sleep=fake.sleep,
        uniform=lambda low, high: high / 2,
        wait=fake.wait,
    )


async def execute(
    ex: Executor,
    targets: list[ModelEntry],
    report: ExecutionReport,
    failure: str | None = None,
    **options: Any,
) -> list[Any]:
    return [
        item
        async for item in ex.execute(
            ChatRequest.model_validate(BODY), targets, report, mock_failure=failure, **options
        )
    ]


async def test_retry_jitter_and_report() -> None:
    fake, report = FakeTime(), ExecutionReport()
    ex = executor(fake, retry_base_delay_ms=100, retry_max_delay_ms=150)
    response = await execute(ex, models(), report, "rate_limit_then_success_2")
    assert isinstance(response[0], NormalizedResponse)
    assert fake.sleeps == [0.05, 0.075]
    assert [a.status for a in report.attempts] == ["error", "error", "success"]
    assert [a.backoff_ms_before for a in report.attempts] == [None, 50, 75]
    assert report.total_elapsed == 0.125 and not report.fallback_used
    bounds: list[tuple[float, float]] = []

    def lower(low: float, high: float) -> float:
        bounds.append((low, high))
        return low

    ex.uniform = lower
    assert ex.delay(10, ProviderUnavailable()) == 0
    assert bounds == [(0, 150)]


@pytest.mark.parametrize(
    "failure,count,fallback",
    [
        ("unavailable", 4, True),
        ("timeout", 4, True),
        ("rate_limit", 4, True),
        ("auth_error", 2, True),
        ("bad_request", 1, False),
        ("malformed_stream", 1, False),
    ],
)
async def test_trigger_matrix(failure: str, count: int, fallback: bool) -> None:
    fake, report = FakeTime(), ExecutionReport()
    ex = executor(fake)
    if fallback:
        await execute(ex, models(), report, failure)
    else:
        with pytest.raises(ProviderError):
            await execute(ex, models(), report, failure)
    assert report.total_attempts == count
    assert report.fallback_used == fallback
    if failure == "auth_error":
        assert not fake.sleeps


async def test_retry_after_cap_and_deadline_skip() -> None:
    fake, report = FakeTime(), ExecutionReport()
    ex = executor(fake, retry_after_max_seconds=1)
    assert ex.delay(0, ProviderRateLimited(429, 2)) == 1
    await execute(ex, models(), report, "retry_after_2")
    assert fake.sleeps == [1, 1]
    fake, report = FakeTime(), ExecutionReport()
    await execute(executor(fake, request_deadline_seconds=1), models(), report, "retry_after_2")
    assert report.total_attempts == 2 and not fake.sleeps
    assert report.fallback_used


@pytest.mark.parametrize("cap", [1, 2, 3, 4])
async def test_global_attempt_cap(cap: int) -> None:
    fake, report = FakeTime(), ExecutionReport()
    targets = [m.model_copy(update={"upstream_model": "echo:unavailable"}) for m in models()]
    with pytest.raises(ProviderUnavailable) as error:
        await execute(executor(fake, request_max_total_attempts=cap), targets, report)
    assert error.value.status_code == 502
    assert report.total_attempts == cap


async def test_deadline_and_no_plausible_time() -> None:
    fake, report = FakeTime(), ExecutionReport()
    fake.timeout_calls = {1}
    with pytest.raises(RequestDeadlineExceeded):
        await execute(executor(fake, request_deadline_seconds=1), models(), report)
    assert fake.now == 1 and report.total_attempts == 1
    fake, report = FakeTime(), ExecutionReport()
    with pytest.raises(RequestDeadlineExceeded):
        await execute(executor(fake, request_deadline_seconds=0.001), models(), report)
    assert report.total_attempts == 0
    fake, report = FakeTime(), ExecutionReport()
    # No time for backoff, but enough to try a healthy fallback immediately.
    await execute(executor(fake, request_deadline_seconds=0.02), models(), report, "timeout")
    assert report.total_attempts == 2 and not fake.sleeps


async def test_skips_allowlist_context_and_unconfigured() -> None:
    fake, report = FakeTime(), ExecutionReport()
    targets = models()
    context = AuthContext(uuid4(), "test", uuid4(), ("backup",))
    await execute(executor(fake), targets, report, context=context)
    assert report.skipped == [("mock-echo", "not_allowed")]
    assert report.total_attempts == 1 and report.fallback_used
    report = ExecutionReport()
    targets[0] = targets[0].model_copy(update={"context_window": 1})
    await execute(executor(fake), targets, report)
    assert report.skipped == [("mock-echo", "context_window")]
    report = ExecutionReport()
    with pytest.raises(ProviderBadRequest):
        await execute(executor(fake), targets[:1], report)
    report = ExecutionReport()
    targets[0] = targets[0].model_copy(update={"context_window": 8192, "provider": "openai"})
    await execute(executor(fake), targets, report)
    assert report.skipped == [("mock-echo", "unconfigured")]
    targets[0] = targets[0].model_copy(update={"enabled": False})
    await execute(executor(fake), targets, ExecutionReport())


@pytest.mark.parametrize("idle", [False, True])
async def test_stream_timeouts_deterministic(idle: bool) -> None:
    fake, report = FakeTime(), ExecutionReport()
    fake.timeout_calls = {2 if idle else 1}
    ex = executor(fake, first_chunk_timeout_seconds=1, stream_idle_timeout_seconds=2)
    chat = ChatRequest.model_validate({**BODY, "stream": True})
    chunks = ex.execute(chat, models(), report)
    if idle:
        with pytest.raises(ProviderTimeout):
            _ = [chunk async for chunk in chunks]
        assert report.total_attempts == 1 and fake.now == 2
    else:
        _ = [chunk async for chunk in chunks]
        assert report.total_attempts == 2 and not report.fallback_used
        assert fake.now == 1.05


async def test_stream_total_deadline() -> None:
    fake, report = FakeTime(), ExecutionReport()
    fake.timeout_calls = {1}
    ex = executor(fake, request_deadline_seconds=1, first_chunk_timeout_seconds=2)
    with pytest.raises(RequestDeadlineExceeded):
        _ = [
            chunk
            async for chunk in ex.execute(
                ChatRequest.model_validate({**BODY, "stream": True}), models(), report
            )
        ]
    assert report.total_attempts == 1 and fake.now == 1


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, None),
        ("garbage", None),
        ("nan", None),
        ("inf", None),
        ("-2", 0),
        ("2", 2),
        ("Thu, 01 Jan 1970 00:00:05 GMT", 5),
    ],
)
def test_retry_after_parsing(value: str | None, expected: float | None) -> None:
    assert parse_retry_after(value, 0) == expected


@pytest.mark.parametrize("kind", ["missing", "disabled", "self", "cycle", "long"])
def test_chain_validation(kind: str) -> None:
    a, b = models()
    if kind == "missing":
        a = a.model_copy(update={"fallbacks": ["missing"]})
    elif kind == "disabled":
        a = a.model_copy(update={"fallbacks": [b.name]})
        b = b.model_copy(update={"enabled": False})
    elif kind == "self":
        a = a.model_copy(update={"fallbacks": [a.name]})
    elif kind == "cycle":
        a = a.model_copy(update={"fallbacks": [b.name]})
        b = b.model_copy(update={"fallbacks": [a.name]})
    else:
        a = a.model_copy(update={"fallbacks": [b.name]})
    with pytest.raises(ValidationError):
        ModelRegistry(models=[a, b], max_chain_length=1 if kind == "long" else 4)


def test_chain_order_dedup_and_tier_warning(caplog: pytest.LogCaptureFixture) -> None:
    a, b = models()
    a = a.model_copy(update={"fallbacks": [b.name, b.name], "tier": "powerful"})
    registry = ModelRegistry(models=[a, b])
    assert StaticFallbackSelector(registry).select(ChatRequest.model_validate(BODY), a) == [a, b]
    assert "fallback_lower_capability" in caplog.text


def test_retry_classification() -> None:
    for error in (ProviderTimeout(), ProviderRateLimited(), ProviderUnavailable()):
        assert error.is_retryable
    for permanent in (ProviderBadRequest(), ProviderAuthError(), ProviderError()):
        assert not permanent.is_retryable


class SlowClockMock(MockProvider):
    def __init__(self, fake: FakeTime) -> None:
        super().__init__()
        self.fake = fake

    async def complete(self, request: ProviderRequest) -> NormalizedResponse:
        self.fake.now += 1
        raise ProviderUnavailable()


async def test_deadline_between_targets() -> None:
    fake, report = FakeTime(), ExecutionReport()
    ex = executor(fake, request_deadline_seconds=1)
    ex.providers["mock"] = SlowClockMock(fake)
    with pytest.raises(RequestDeadlineExceeded):
        await execute(ex, models(), report)
    assert report.total_attempts == 1


async def test_context_rejection_only_larger_fallback() -> None:
    from app.providers.errors import ProviderContextWindowExceeded

    class ContextMock(MockProvider):
        async def complete(self, request: ProviderRequest) -> NormalizedResponse:
            if request.upstream_model == "echo":
                raise ProviderContextWindowExceeded(400)
            return await super().complete(request)

    fake, report = FakeTime(), ExecutionReport()
    ex = executor(fake)
    ex.providers["mock"] = ContextMock()
    a, b = models()
    c = b.model_copy(update={"name": "larger", "upstream_model": "larger", "context_window": 16384})
    await execute(ex, [a, b, c], report)
    assert report.total_attempts == 2 and report.final_target == c
    assert report.skipped == [("backup", "context_window")]


async def test_stream_deadline_after_emission() -> None:
    fake, report = FakeTime(), ExecutionReport()
    ex = executor(fake, request_deadline_seconds=1)
    stream = ex.execute(ChatRequest.model_validate({**BODY, "stream": True}), models(), report)
    await anext(stream)
    fake.now = 1
    with pytest.raises(RequestDeadlineExceeded):
        await anext(stream)
    assert report.total_attempts == 1


async def test_deadline_admission_after_sleep() -> None:
    fake, report = FakeTime(), ExecutionReport()

    async def oversleep(seconds: float) -> None:
        fake.now += 2

    ex = executor(fake, request_deadline_seconds=1)
    ex.sleep = oversleep
    with pytest.raises(RequestDeadlineExceeded):
        await execute(ex, models(), report, "timeout")
    assert report.total_attempts == 1


async def test_ingress_budget_deducted() -> None:
    fake, report = FakeTime(), ExecutionReport(budget_seconds=0.001)
    with pytest.raises(RequestDeadlineExceeded):
        await execute(executor(fake), models(), report)
    assert report.total_attempts == 0


async def test_skips_preserve_last_executed_target() -> None:
    fake, report = FakeTime(), ExecutionReport()
    a, b = models()
    b = b.model_copy(update={"provider": "openai"})
    with pytest.raises(ProviderUnavailable):
        await execute(executor(fake), [a, b], report, "unavailable")
    assert report.final_target == a and not report.fallback_used
    fake, report = FakeTime(), ExecutionReport(budget_seconds=0)
    context = AuthContext(uuid4(), "none", uuid4(), ())
    with pytest.raises(RequestDeadlineExceeded):
        await execute(executor(fake), [a, b], report, context=context)
    assert not report.attempts and report.final_target is None


async def test_unconfigured_skip_preserves_final_rate_limit() -> None:
    fake, report = FakeTime(), ExecutionReport()
    a, b = models()
    b = b.model_copy(update={"provider": "openai"})
    with pytest.raises(ProviderRateLimited):
        await execute(executor(fake), [a, b], report, "rate_limit")
    assert report.final_target == a and report.total_attempts == 3
