import asyncio
from threading import Event

import pytest

from app.core.config import Settings
from app.services.embedding_queue import EmbedderBusy, EmbeddingQueue
from app.services.semantic_guard import SemanticGuard


async def test_admission_recovers_from_poisoned_estimate_without_oversubscribing() -> None:
    now = [0.0]
    queue = EmbeddingQueue(
        lambda texts: [[1.0] for _ in texts],
        workers=1,
        queue_size=8,
        batch_max=8,
        batch_window_ms=3,
        initial_service_ms=500,
        clock=lambda: now[0],
        probe_interval_ms=25,
    )
    try:
        queue.admit(40)
        with pytest.raises(EmbedderBusy):
            queue.admit(40)
        now[0] = 0.024
        with pytest.raises(EmbedderBusy):
            queue.admit(40)
        now[0] = 0.025
        queue.admit(40)
        assert queue.counters["admission_recovery_probes"] == 2
        for _ in range(9):
            queue.observe(10, 1)
        queue.admit(40)
        assert queue.service_ms < 12
    finally:
        await queue.close()


async def test_per_text_estimator_resists_pause_and_recovers() -> None:
    queue = EmbeddingQueue(
        lambda texts: [[1.0] for _ in texts],
        workers=1,
        queue_size=64,
        batch_max=8,
        batch_window_ms=3,
        initial_service_ms=10,
    )
    try:
        for _ in range(9):
            queue.observe(80, 8)
        assert queue.service_ms == 10
        queue.observe(8000, 8)
        assert queue.service_ms == 10
        for _ in range(20):
            queue.observe(500, 1, completed=False)
        assert queue.service_ms == 10
        assert queue.per_text_ms[-1] == 500
        assert queue.counters["estimator_abandoned_batches_ignored"] == 20
        queue.admit(40)
        for _ in range(9):
            queue.observe(16, 8)
        assert queue.service_ms < 3
        assert queue.per_text_ms[-1] == 2
    finally:
        await queue.close()


def test_default_guard_recovers_with_frequent_probes_and_open_fraction() -> None:
    clock = [0.0]
    guard = SemanticGuard(Settings(cache_semantic_guard_failures=1), lambda: clock[0])
    for _ in range(8):
        ticket = guard.acquire()
        assert ticket is not None
        guard.record(ticket, False)
        assert guard.acquire() is None
        clock[0] += 0.101
    assert guard.cooldown == 0.1
    assert guard.open_fraction() == pytest.approx(1)
    ticket = guard.acquire()
    assert ticket is not None
    guard.record(ticket, True)
    clock[0] += 0.101
    assert guard.open_fraction() == pytest.approx(8 / 9)


def test_sequential_half_open_probes_release_slots() -> None:
    clock = [0.0]
    guard = SemanticGuard(
        Settings(cache_semantic_guard_failures=1, cache_semantic_guard_probes=2),
        lambda: clock[0],
    )
    ticket = guard.acquire()
    assert ticket is not None
    guard.record(ticket, False)
    clock[0] = 1
    for _ in range(2):
        ticket = guard.acquire()
        assert ticket is not None
        guard.record(ticket, True)
    assert guard.state == "closed"


def test_guard_window_backoff_and_recovery() -> None:
    time = [0.0]
    settings = Settings(
        cache_semantic_guard_failures=2,
        cache_semantic_guard_window_ms=100,
        cache_semantic_guard_cooldown_ms=50,
        cache_semantic_guard_max_ms=100,
        cache_semantic_guard_probes=2,
        cache_semantic_guard_backoff_factor=2,
    )
    guard = SemanticGuard(settings, lambda: time[0])
    ticket = guard.acquire()
    assert ticket is not None
    guard.record(ticket, False)
    time[0] = 0.11
    guard.record(ticket, False)
    assert str(guard.state) == "closed"
    guard.record(ticket, False)
    assert guard.acquire() is None and guard.cooldown == 0.1
    guard.record(ticket, True)
    assert str(guard.state) == "open"

    time[0] = 0.17
    probe = guard.acquire()
    assert probe is not None and guard.acquire() == probe
    assert guard.acquire() is None
    guard.record(probe, None)
    assert guard.acquire() == probe
    guard.record(probe, False)
    time[0] = 0.24
    assert guard.acquire() is None
    time[0] = 0.28
    probe = guard.acquire()
    assert probe is not None and guard.acquire() == probe
    guard.record(probe, True)
    assert str(guard.state) == "half_open"
    guard.record(probe, True)
    assert guard.acquire() is not None and guard.cooldown == 0.05


async def test_filled_and_partial_batches_keep_input_order() -> None:
    calls: list[list[str]] = []

    def encode(texts: list[str]) -> list[list[float]]:
        calls.append(texts)
        return [[float(text)] for text in texts]

    queue = EmbeddingQueue(
        encode, workers=1, queue_size=8, batch_max=3, batch_window_ms=3, initial_service_ms=1
    )
    try:
        assert await asyncio.gather(*(queue.submit(str(i)) for i in range(5))) == [
            [float(i)] for i in range(5)
        ]
        assert calls == [["0", "1", "2"], ["3", "4"]]
        assert queue.counters["batches"] == 2
        assert await asyncio.wait_for(queue.submit("5"), 0.25) == [5.0]
        assert calls[-1] == ["5"]
    finally:
        await queue.close()


async def test_lookup_priority_and_timed_out_jobs_never_execute() -> None:
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = Event()
    calls: list[str] = []

    def encode(texts: list[str]) -> list[list[float]]:
        calls.extend(texts)
        if texts == ["running"]:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)
        return [[1.0] for _ in texts]

    queue = EmbeddingQueue(
        encode, workers=1, queue_size=4, batch_max=2, batch_window_ms=0, initial_service_ms=1
    )
    initial = asyncio.create_task(queue.submit("running"))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        running = next(iter(queue.running))
        queue.running[running] = (loop.time(), 1)
        queue.admit(40)
        queue.running[running] = (loop.time() - 0.05, 1)
        with pytest.raises(EmbedderBusy):
            queue.admit(40)
        ended = loop.time() + 0.03
        flood = [asyncio.create_task(queue.submit(str(i), deadline=ended)) for i in range(25)]
        outcomes = await asyncio.gather(*flood, return_exceptions=True)
        assert sum(isinstance(value, TimeoutError) for value in outcomes) == 4
        assert sum(isinstance(value, asyncio.QueueFull) for value in outcomes) == 21
        assert queue.counters["max_queue_depth"] == 4
        assert queue.counters["abandoned_cancelled"] == 4
        assert queue.queued == 0

        store = asyncio.create_task(queue.submit("store", background=True))
        lookup = asyncio.create_task(queue.submit("lookup"))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(initial, lookup, store)
        await asyncio.sleep(0)
        assert calls == ["running", "lookup", "store"]
        assert queue.pending == 0
    finally:
        release.set()
        await queue.close()


async def test_expired_job_is_removed_before_batch_window() -> None:
    def encode(texts: list[str]) -> list[list[float]]:
        raise AssertionError(f"Unexpected embedding {texts}")

    queue = EmbeddingQueue(
        encode, workers=1, queue_size=1, batch_max=2, batch_window_ms=1000, initial_service_ms=0
    )
    try:
        with pytest.raises(TimeoutError):
            await queue.submit("expired", deadline=asyncio.get_running_loop().time())
        assert queue.queued == 0
    finally:
        await queue.close()


@pytest.mark.parametrize("expire_at", ["dispatch", "worker"])
async def test_expired_job_never_enters_inference(expire_at: str) -> None:
    def encode(texts: list[str]) -> list[list[float]]:
        raise AssertionError(f"Unexpected embedding {texts}")

    queue = EmbeddingQueue(
        encode, workers=1, queue_size=1, batch_max=2, batch_window_ms=500, initial_service_ms=1
    )
    loop = asyncio.get_running_loop()
    pending = asyncio.create_task(queue.submit("expired", deadline=loop.time() + 5))
    try:
        await asyncio.sleep(0)
        job = queue.lookups[0]
        if expire_at == "dispatch":
            job.deadline = loop.time()
        else:
            # The worker checks elapsed monotonic time again after dispatch.
            job.queued_perf -= 10
        assert queue.wakeup is not None
        queue.wakeup.cancel()
        queue._dispatch()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(pending, 1)
        assert queue.counters["abandoned_cancelled"] == 1
        assert queue.counters["batches"] == 0
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        await queue.close()


async def test_failed_batch_and_closed_queue() -> None:
    queue = EmbeddingQueue(
        lambda texts: [],
        workers=1,
        queue_size=2,
        batch_max=2,
        batch_window_ms=0,
        initial_service_ms=1,
    )
    try:
        with pytest.raises(ValueError, match="Unexpected number"):
            await queue.submit("invalid")
        queue.batch_window = 5
        waiting = asyncio.create_task(queue.submit("pending"))
        await asyncio.sleep(0)
        await queue.close()
        with pytest.raises(RuntimeError, match="closed"):
            await waiting
        with pytest.raises(RuntimeError, match="closed"):
            await queue.submit("closed")
    finally:
        await queue.close()


async def test_dispatched_job_cancelled_before_executor_start() -> None:
    def encode(texts: list[str]) -> list[list[float]]:
        raise AssertionError(f"Unexpected embedding {texts}")

    queue = EmbeddingQueue(
        encode, workers=1, queue_size=2, batch_max=2, batch_window_ms=500, initial_service_ms=1
    )
    try:
        request = asyncio.create_task(queue.submit("abandoned"))
        await asyncio.sleep(0)
        assert queue.wakeup is not None
        queue.wakeup.cancel()
        queue._dispatch()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
        await queue.close()
        assert queue.counters["abandoned_cancelled"] == 1
        assert queue.counters["batches"] == 0
    finally:
        await queue.close()
