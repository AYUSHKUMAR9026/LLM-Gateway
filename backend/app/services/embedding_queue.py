"""Deadline-aware CPU embedding dispatch, with lookup work ahead of storage."""

import asyncio
import statistics
import time
from collections import Counter, deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from app.observability.context import observe


class EmbedderBusy(Exception):
    """The pending work is unlikely to fit in this lookup's budget."""


@dataclass(eq=False)
class EmbeddingJob:
    text: str
    result: asyncio.Future[list[float]]
    queued_at: float
    queued_perf: float
    deadline: float | None
    abandoned_at: float | None = None


class EmbeddingQueue:
    def __init__(
        self,
        encode: Callable[[list[str]], list[list[float]]],
        *,
        workers: int,
        queue_size: int,
        batch_max: int,
        batch_window_ms: float,
        initial_service_ms: float,
        estimator_window: int = 9,
        estimator_alpha: float = 0.5,
        outlier_factor: float = 3.0,
        clock: Callable[[], float] = time.monotonic,
        probe_interval_ms: float = 25,
    ) -> None:
        self.encode = encode
        self.workers = workers
        self.queue_size = queue_size
        self.batch_max = batch_max
        self.batch_window = batch_window_ms / 1000
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="embedding-cpu")
        self.lookups: deque[EmbeddingJob] = deque()
        self.stores: deque[EmbeddingJob] = deque()
        self.running: dict[asyncio.Task[None], tuple[float, int]] = {}
        self.wakeup: asyncio.TimerHandle | None = None
        self.closed = False
        self.service_ms = initial_service_ms
        self.clock = clock
        self.probe_interval = probe_interval_ms / 1000
        self.last_probe = float("-inf")
        self.estimator_alpha = estimator_alpha
        self.outlier_factor = outlier_factor
        self.per_text_ms: deque[float] = deque(maxlen=estimator_window)
        self.service_samples: deque[float] = deque(maxlen=estimator_window)
        self.counters: Counter[str] = Counter()
        self.latencies: deque[float] = deque(maxlen=1000)
        self.queue_wait_ms: deque[float] = deque(maxlen=1000)
        self.inference_ms: deque[float] = deque(maxlen=1000)
        self.inference_cpu_ms: deque[float] = deque(maxlen=1000)

    @property
    def queued(self) -> int:
        return len(self.lookups) + len(self.stores)

    @property
    def pending(self) -> int:
        return self.queued + sum(size for _, size in self.running.values())

    def admit(self, budget_ms: float) -> None:
        now = self.clock()
        ready = [0.0] * (self.workers - len(self.running))
        for start, size in self.running.values():
            elapsed = (now - start) * 1000
            predicted = self.service_ms * size
            if elapsed >= max(predicted * self.outlier_factor, budget_ms):
                ready.append(budget_ms)
            else:
                ready.append(max(0.0, predicted - elapsed))
        jobs = [
            job
            for job in self.lookups
            if not job.result.done() and (job.deadline is None or job.deadline > now)
        ]
        pending = len(jobs) + 1
        for offset in range(0, pending, self.batch_max):
            worker = min(range(self.workers), key=ready.__getitem__)
            size = min(self.batch_max, pending - offset)
            # The batching window elapses while workers run, not after every wave.
            window = max(
                0.0, self.batch_window * 1000 - ((now - jobs[0].queued_at) * 1000 if jobs else 0.0)
            )
            ready[worker] = max(ready[worker], window) + self.service_ms * size
        if ready[worker] > budget_ms:
            if not self.pending and now - self.last_probe >= self.probe_interval:
                self.last_probe = now
                self.counters["admission_recovery_probes"] += 1
                return
            self.counters["shed_predicted_deadline"] += 1
            raise EmbedderBusy

    def observe(self, duration_ms: float, size: int, *, completed: bool = True) -> None:
        """Estimate milliseconds per text; a single pause cannot poison admission."""
        sample = duration_ms / size
        self.per_text_ms.append(sample)
        if not completed:
            self.counters["estimator_abandoned_batches_ignored"] += 1
            return
        self.service_samples.append(sample)
        median = statistics.median(self.service_samples)
        clipped = min(median, max(0.01, self.service_ms) * self.outlier_factor)
        self.service_ms += self.estimator_alpha * (clipped - self.service_ms)

    async def submit(
        self,
        text: str,
        *,
        deadline: float | None = None,
        background: bool = False,
    ) -> list[float]:
        if self.closed:
            raise RuntimeError("Embedding queue closed")
        if self.queued >= self.queue_size:
            raise asyncio.QueueFull
        loop = asyncio.get_running_loop()
        job = EmbeddingJob(text, loop.create_future(), loop.time(), time.perf_counter(), deadline)
        queue = self.stores if background else self.lookups
        queue.append(job)
        self.counters["max_queue_depth"] = max(self.counters["max_queue_depth"], self.queued)
        self._schedule()
        try:
            async with asyncio.timeout_at(deadline):
                return await job.result
        except (asyncio.CancelledError, TimeoutError):
            job.abandoned_at = time.perf_counter()
            if job in queue:
                queue.remove(job)
                self.counters["abandoned_cancelled"] += 1
                self._schedule()
            raise

    def _schedule(self) -> None:
        if self.wakeup is not None:
            self.wakeup.cancel()
            self.wakeup = None
        queue = self.lookups or self.stores
        if self.closed or not queue or len(self.running) >= self.workers:
            return
        now = asyncio.get_running_loop().time()
        due = now if len(queue) >= self.batch_max else queue[0].queued_at + self.batch_window
        for job in queue:
            if job.deadline is not None:
                due = min(due, job.deadline - self.service_ms / 1000)
        self.wakeup = asyncio.get_running_loop().call_at(due, self._dispatch)

    def _dispatch(self) -> None:
        self.wakeup = None
        queue = self.lookups or self.stores
        now = asyncio.get_running_loop().time()
        batch: list[EmbeddingJob] = []
        while queue and len(batch) < self.batch_max:
            job = queue.popleft()
            if job.result.done():
                self.counters["abandoned_cancelled"] += 1
            elif job.deadline is not None and now >= job.deadline:
                job.result.set_exception(TimeoutError())
                self.counters["abandoned_cancelled"] += 1
            else:
                batch.append(job)
        if batch:
            task = asyncio.create_task(self._run(batch), name="embedding-batch")
            self.running[task] = (self.clock(), len(batch))
            task.add_done_callback(self._finished)
        self._schedule()

    async def _run(self, batch: list[EmbeddingJob]) -> None:
        loop = asyncio.get_running_loop()
        captured: list[float] = []
        cpu: list[float] = []
        active: list[EmbeddingJob] = []

        def forward() -> list[list[float]]:
            now = time.perf_counter()
            active.extend(
                job
                for job in batch
                if not job.result.done()
                and (job.deadline is None or now - job.queued_perf < job.deadline - job.queued_at)
            )
            if not active:
                return []
            captured.append(now)
            cpu.append(time.thread_time())
            try:
                return self.encode([job.text for job in active])
            finally:
                cpu.append(time.thread_time())
                captured.append(time.perf_counter())

        try:
            vectors = await loop.run_in_executor(self.executor, forward)
            if len(vectors) != len(active):
                raise ValueError("Unexpected number of embeddings in batch")
        except Exception as error:
            for job in batch:
                if not job.result.done():
                    job.result.set_exception(error)
        else:
            for job, vector in zip(active, vectors, strict=True):
                if not job.result.done():
                    job.result.set_result(vector)
        finally:
            self.counters["abandoned_cancelled"] += len(batch) - len(active)
            for job in batch:
                if job not in active and not job.result.done():
                    job.result.set_exception(TimeoutError())
            if len(captured) == 2:
                began, ended = captured
                duration = (ended - began) * 1000
                self.observe(
                    duration, len(active), completed=any(job.abandoned_at is None for job in active)
                )
                self.inference_ms.append(duration)
                observe("embedder_inference_seconds", duration / 1000)
                self.inference_cpu_ms.append((cpu[1] - cpu[0]) * 1000)
                self.counters["batches"] += 1
                self.counters["texts"] += len(active)
                for job in active:
                    observe("embedder_wait_seconds", began - job.queued_perf)
                    self.queue_wait_ms.append((began - job.queued_perf) * 1000)
                    self.latencies.append((ended - job.queued_perf) * 1000)
                    if job.abandoned_at is not None and ended > job.abandoned_at:
                        self.counters["abandoned_running"] += 1
                        wasted = ended - max(began, job.abandoned_at)
                        self.counters["abandoned_worker_ms"] += round(wasted * 1000 / len(active))

    def _finished(self, task: asyncio.Task[None]) -> None:
        self.running.pop(task)
        if not task.cancelled():
            task.exception()
        self._schedule()

    async def close(self) -> None:
        self.closed = True
        self._schedule()
        for queue in (self.lookups, self.stores):
            while queue:
                result = queue.popleft().result
                if not result.done():
                    result.set_exception(RuntimeError("Embedding queue closed"))
        if self.running:
            await asyncio.gather(*self.running, return_exceptions=True)
        await asyncio.to_thread(self.executor.shutdown, wait=True, cancel_futures=True)
