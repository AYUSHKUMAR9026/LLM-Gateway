"""Bounded CPU embedding workers. Optional ML imports happen on a worker, never the loop."""

import asyncio
import gc
import hashlib
import importlib
import math
import os
import re
from collections import OrderedDict
from pathlib import Path
from typing import Any, Protocol

from app.core.config import Settings
from app.services.embedding_queue import EmbeddingQueue

DIMENSION = 384


class Embedder(Protocol):
    model_name: str

    async def embed(self, text: str) -> list[float]: ...


def available_cpus() -> int:
    affinity = getattr(os, "sched_getaffinity", None)
    capacity = len(affinity(0)) if affinity is not None else os.cpu_count() or 1
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if quota != "max":
            capacity = min(capacity, int(quota) // int(period))
    except (OSError, ValueError, ZeroDivisionError):
        pass
    return max(1, capacity)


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
        self.workers = settings.cache_embedding_workers or min(
            32, max(1, (available_cpus() - 1) // settings.cache_embedding_intraop_threads)
        )
        self.scheduler = EmbeddingQueue(
            self._encode_many,
            workers=self.workers,
            queue_size=settings.cache_embedding_queue_size,
            batch_max=settings.cache_embed_batch_max,
            batch_window_ms=settings.cache_embed_batch_window_ms,
            initial_service_ms=settings.cache_embedding_initial_service_ms,
            estimator_window=settings.cache_embedding_estimator_window,
            estimator_alpha=settings.cache_embedding_estimator_alpha,
            outlier_factor=settings.cache_embedding_outlier_factor,
            probe_interval_ms=settings.cache_embedding_probe_interval_ms,
        )
        self.model: Any = None

    @property
    def pending(self) -> int:
        return self.scheduler.pending

    def admit(self, budget_ms: float) -> None:
        self.scheduler.admit(budget_ms)

    def _load(self) -> None:
        torch = importlib.import_module("torch")
        torch.set_num_threads(self.settings.cache_embedding_intraop_threads)
        if torch.get_num_interop_threads() != self.settings.cache_embedding_interop_threads:
            torch.set_num_interop_threads(self.settings.cache_embedding_interop_threads)
        module = importlib.import_module("sentence_transformers")
        self.model = module.SentenceTransformer(
            str(self.settings.cache_model_path),
            device="cpu",
            local_files_only=True,
            trust_remote_code=False,
        )
        self._encode("warmup")
        # Collect the model loader's temporary object graph before accepting traffic.
        gc.collect()

    def _encode(self, text: str) -> list[float]:
        if self.model is None:
            raise RuntimeError(
                "Embedding model unavailable; install semantic extra and baked weights"
            )
        return normalized(
            [float(x) for x in self.model.encode(text, normalize_embeddings=True).tolist()]
        )

    def _encode_many(self, texts: list[str]) -> list[list[float]]:
        if len(texts) == 1:
            return [self._encode(texts[0])]
        if self.model is None:
            raise RuntimeError("Embedding model unavailable")
        vectors = self.model.encode(texts, batch_size=len(texts), normalize_embeddings=True)
        return [normalized([float(x) for x in vector]) for vector in vectors.tolist()]

    async def start(self) -> None:
        await asyncio.get_running_loop().run_in_executor(self.scheduler.executor, self._load)

    async def embed(
        self, text: str, *, deadline: float | None = None, background: bool = False
    ) -> list[float]:
        return await self.scheduler.submit(text, deadline=deadline, background=background)

    async def close(self) -> None:
        await self.scheduler.close()


class EmbeddingLRU:
    def __init__(self, embedder: Embedder, capacity: int) -> None:
        self.embedder, self.capacity = embedder, capacity
        self.model_name = embedder.model_name
        self.values: OrderedDict[str, tuple[float, ...]] = OrderedDict()

    def contains(self, text: str) -> bool:
        return self.key(text) in self.values

    def key(self, text: str) -> str:
        # Restrict this equivalence to the uncased MiniLM tokenizer and ASCII text.
        if (
            self.model_name == "sentence-transformers/all-MiniLM-L6-v2"
            and text.isascii()
            and all(ord(character) >= 32 or character in " \t\r\n" for character in text)
        ):
            return " ".join(text.lower().split())
        return text

    async def embed(
        self, text: str, *, deadline: float | None = None, background: bool = False
    ) -> list[float]:
        key = self.key(text)
        if key in self.values:
            self.values.move_to_end(key)
            return list(self.values[key])
        if isinstance(self.embedder, SentenceTransformerEmbedder):
            embedded = await self.embedder.embed(text, deadline=deadline, background=background)
        else:
            embedded = await self.embedder.embed(text)
        result = normalized(embedded)
        if deadline is not None and asyncio.get_running_loop().time() >= deadline:
            raise TimeoutError
        if self.capacity:
            self.values[key] = tuple(result)
            self.values.move_to_end(key)
            while len(self.values) > self.capacity:
                self.values.popitem(last=False)
        return result
