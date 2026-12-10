"""Optional bounded CPU cross-encoder. Busy, failed or timed-out work is a miss."""

import asyncio
import importlib
import json
import math
from pathlib import Path
from typing import Any, Protocol

from app.services.embedding_queue import EmbeddingQueue


class Verifier(Protocol):
    async def score(self, left: str, right: str, *, deadline: float) -> float: ...


class CrossEncoderVerifier:
    def __init__(self, path: Path, *, workers: int = 1, queue_size: int = 8) -> None:
        self.path = path
        self.model: Any = None
        self.scheduler = EmbeddingQueue(
            self._predict,
            workers=workers,
            queue_size=queue_size,
            batch_max=1,
            batch_window_ms=0,
            initial_service_ms=10,
        )

    def _load(self) -> None:
        module = importlib.import_module("sentence_transformers")
        self.model = module.CrossEncoder(
            str(self.path), device="cpu", local_files_only=True, trust_remote_code=False
        )

    async def start(self) -> None:
        await asyncio.get_running_loop().run_in_executor(self.scheduler.executor, self._load)

    def _predict(self, pairs: list[str]) -> list[list[float]]:
        if self.model is None:
            raise RuntimeError("Verifier unavailable")
        scores = self.model.predict([json.loads(pair) for pair in pairs])
        return [[float(score)] for score in scores]

    async def score(self, left: str, right: str, *, deadline: float) -> float:
        budget = (deadline - asyncio.get_running_loop().time()) * 1000
        self.scheduler.admit(budget)
        vector = await self.scheduler.submit(json.dumps([left, right]), deadline=deadline)
        score = vector[0]
        if not math.isfinite(score):
            raise ValueError("Non-finite verifier score")
        return score

    async def close(self) -> None:
        await self.scheduler.close()
