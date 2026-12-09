"""Bounded CPU embedding workers. Optional ML imports happen on a worker, never the loop."""

import asyncio
import hashlib
import importlib
import math
import re
import time
from collections import Counter, OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Protocol

from app.core.config import Settings

DIMENSION = 384


class Embedder(Protocol):
    model_name: str

    async def embed(self, text: str) -> list[float]: ...


class EmbedderBusy(Exception):
    """The pending work is unlikely to fit in this lookup's budget."""


def normalized(vector: list[float]) -> list[float]:
    if len(vector) != DIMENSION or not all(math.isfinite(x) for x in vector):
        raise ValueError("Invalid embedding dimension or values")
    length = math.sqrt(sum(x * x for x in vector))
    if not length:
        raise ValueError("Zero embedding")
    return [x / length for x in vector]


class FakeEmbedder:
    model_name = "fake-hash-v1"

    async def embed(self, text: str) -> list[float]:
        vector = [0.0] * DIMENSION
        for word in re.findall(r"\w+", text.lower()) or [text]:
            token = hashlib.sha256(word.encode()).digest()
            vector[int.from_bytes(token[:4]) % DIMENSION] += 1
        return normalized(vector)


class SentenceTransformerEmbedder:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.model_name = settings.cache_embedding_model
        self.executor = ThreadPoolExecutor(
            max_workers=settings.cache_embedding_workers, thread_name_prefix="embedding-cpu"
        )
        self.model: Any = None
        self.pending = 0
        self.latencies: deque[float] = deque(maxlen=1000)
        self.queue_wait_ms: deque[float] = deque(maxlen=1000)
        self.inference_ms: deque[float] = deque(maxlen=1000)
        self.counters: Counter[str] = Counter()
        self.service_ms = settings.cache_semantic_max_wait_ms / 3

    def admit(self, budget_ms: float) -> None:
        waves = 1 + self.pending // self.settings.cache_embedding_workers
        if self.service_ms * waves > budget_ms:
            raise EmbedderBusy

    def _load(self) -> None:
        torch = importlib.import_module("torch")
        torch.set_num_threads(1)
        module = importlib.import_module("sentence_transformers")
        self.model = module.SentenceTransformer(
            str(self.settings.cache_model_path),
            device="cpu",
            local_files_only=True,
            trust_remote_code=False,
        )
        self._encode("warmup")

    def _encode(self, text: str) -> list[float]:
        if self.model is None:
            raise RuntimeError(
                "Embedding model unavailable; install semantic extra and baked weights"
            )
        return normalized(
            [float(x) for x in self.model.encode(text, normalize_embeddings=True).tolist()]
        )

    async def start(self) -> None:
        await asyncio.get_running_loop().run_in_executor(self.executor, self._load)

    async def embed(self, text: str) -> list[float]:
        if (
            self.pending
            >= self.settings.cache_embedding_queue_size + self.settings.cache_embedding_workers
        ):
            raise asyncio.QueueFull
        self.pending += 1
        started = time.perf_counter()
        worker_started: float | None = None
        worker_ended: float | None = None
        abandoned: float | None = None

        def run() -> list[float]:
            nonlocal worker_started, worker_ended
            worker_started = time.perf_counter()
            try:
                return self._encode(text)
            finally:
                worker_ended = time.perf_counter()

        submitted = self.executor.submit(run)
        future = asyncio.wrap_future(submitted)

        def completed(task: asyncio.Future[list[float]]) -> None:
            self.pending -= 1
            if worker_started is not None and worker_ended is not None:
                service_ms = (worker_ended - worker_started) * 1000
                self.queue_wait_ms.append((worker_started - started) * 1000)
                self.inference_ms.append(service_ms)
                self.service_ms = 0.8 * self.service_ms + 0.2 * service_ms
                if abandoned is not None and worker_ended > abandoned:
                    self.counters["abandoned_running"] += 1
                    self.counters["abandoned_worker_ms"] += round((worker_ended - abandoned) * 1000)
            if not task.cancelled():
                self.latencies.append((time.perf_counter() - started) * 1000)
                task.exception()  # A timed-out caller does not orphan an eventual worker error.

        future.add_done_callback(completed)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            # Deadlined jobs still waiting for a worker no longer need CPU time.
            # A running job keeps its slot until the worker actually finishes.
            abandoned = time.perf_counter()
            if submitted.cancel():
                self.counters["abandoned_cancelled"] += 1
            raise

    async def close(self) -> None:
        await asyncio.to_thread(self.executor.shutdown, wait=True, cancel_futures=True)


class EmbeddingLRU:
    def __init__(self, embedder: Embedder, capacity: int) -> None:
        self.embedder, self.capacity = embedder, capacity
        self.model_name = embedder.model_name
        self.values: OrderedDict[str, tuple[float, ...]] = OrderedDict()

    def contains(self, text: str) -> bool:
        return text in self.values

    async def embed(self, text: str) -> list[float]:
        if text in self.values:
            self.values.move_to_end(text)
            return list(self.values[text])
        result = normalized(await self.embedder.embed(text))
        if self.capacity:
            self.values[text] = tuple(result)
            self.values.move_to_end(text)
            while len(self.values) > self.capacity:
                self.values.popitem(last=False)
        return result
