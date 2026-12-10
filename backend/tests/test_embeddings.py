import asyncio
import math
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import patch

import pytest

from app.core.config import Settings
from app.services.embedding_queue import EmbedderBusy
from app.services.embeddings import (
    EmbeddingLRU,
    FakeEmbedder,
    SentenceTransformerEmbedder,
    available_cpus,
    normalized,
)


@pytest.mark.parametrize(("quota", "cpus"), [("250000 100000", 2), ("unavailable", 8)])
def test_cgroup_capacity_caps_affinity(quota: str, cpus: int) -> None:
    with (
        patch(
            "app.services.embeddings.os.sched_getaffinity", return_value=set(range(8)), create=True
        ),
        patch.object(Path, "read_text", return_value=quota),
    ):
        assert available_cpus() == cpus


async def test_embedding_wait_estimate_rejects_over_budget(settings: Settings) -> None:
    embedder = SentenceTransformerEmbedder(settings)
    try:
        embedder.scheduler.service_ms = 39
        embedder.admit(45)
        embedder.admit(40)  # One idle recovery probe is permitted, then bounded.
        with pytest.raises(EmbedderBusy):
            embedder.admit(40)
    finally:
        await embedder.close()


async def test_normalized_lru() -> None:
    for invalid in ([], [0.0] * 384, [math.nan] * 384, [math.inf] * 384):
        with pytest.raises(ValueError):
            normalized(invalid)
    fake = FakeEmbedder()
    cache = EmbeddingLRU(fake, 2)
    a = await cache.embed("hello world")
    assert sum(x * x for x in a) == pytest.approx(1)
    a[0] = 999
    assert (await cache.embed("hello world"))[0] != 999
    await cache.embed("other")
    await cache.embed("third")
    assert "hello world" not in cache.values
    assert len(EmbeddingLRU(fake, 0).values) == 0
    assert await fake.embed("")


async def test_workers_load_bounds_and_loop(settings: Settings) -> None:
    loop = asyncio.get_running_loop()
    running = asyncio.Event()
    can_finish = Event()

    class Vector:
        def tolist(self) -> list[float]:
            return [1.0] * 384

    class Model:
        def __init__(self, *args: Any, **kw: Any) -> None:
            assert kw["local_files_only"] and kw["device"] == "cpu"

        def encode(self, text: str | list[str], **kw: Any) -> Any:
            if isinstance(text, list):
                return VectorBatch(text)
            if text == "one":
                loop.call_soon_threadsafe(running.set)
                assert can_finish.wait(5)
            return Vector()

    class VectorBatch:
        def __init__(self, texts: list[str]) -> None:
            self.texts = texts

        def tolist(self) -> list[list[float]]:
            return [Vector().tolist() for _ in self.texts]

    class Torch:
        @staticmethod
        def set_num_threads(n: int) -> None:
            assert n == 1

        @staticmethod
        def get_num_interop_threads() -> int:
            return 9

        @staticmethod
        def set_num_interop_threads(n: int) -> None:
            assert n == 1

    class Module:
        SentenceTransformer = Model

    embedder = SentenceTransformerEmbedder(
        settings.model_copy(update={"cache_embedding_workers": 1, "cache_embedding_queue_size": 1})
    )
    with pytest.raises(RuntimeError):
        embedder._encode("before startup")
    with pytest.raises(RuntimeError, match="Embedding model unavailable"):
        embedder._encode_many(["before", "startup"])
    with patch("app.services.embeddings.importlib.import_module", side_effect=[Torch, Module]):
        await embedder.start()
    one = asyncio.create_task(embedder.embed("one"))
    try:
        await asyncio.wait_for(running.wait(), 5)
        two = asyncio.create_task(embedder.embed("two"))
        await asyncio.sleep(0)
        with pytest.raises(asyncio.QueueFull):
            await embedder.embed("full")
        two.cancel()
        await asyncio.gather(two, return_exceptions=True)
        assert embedder.pending == 1
        one.cancel()
        await asyncio.gather(one, return_exceptions=True)
        assert embedder.pending == 1
        can_finish.set()
        assert await embedder.embed("three")
        await asyncio.sleep(0)
        assert embedder.pending == 0 and len(embedder.scheduler.latencies) == 2
    finally:
        can_finish.set()
        await embedder.close()

    batching = SentenceTransformerEmbedder(
        settings.model_copy(update={"cache_embedding_queue_size": 2})
    )
    try:
        with patch("app.services.embeddings.importlib.import_module", side_effect=[Torch, Module]):
            await batching.start()
        assert len(await asyncio.gather(batching.embed("four"), batching.embed("five"))) == 2
        assert batching.scheduler.counters["batches"] == 1
        lru = EmbeddingLRU(batching, 4)
        assert lru.key("  HELLO\tWORLD  ") == "hello world"
        assert lru.key("CAFÉ") == "CAFÉ"
    finally:
        await batching.close()


@pytest.mark.real_embedder
@pytest.mark.skipif(
    __import__("os").getenv("RUN_REAL_EMBEDDER") != "1", reason="manual CPU model test"
)
async def test_real_paraphrase() -> None:
    embedder = SentenceTransformerEmbedder(Settings())
    try:
        await embedder.start()
        a = await embedder.embed("How can I reset my password?")
        b = await embedder.embed("What are the steps to change a forgotten password?")
        c = await embedder.embed("The elephant sleeps beneath an apple tree.")
        assert sum(x * y for x, y in zip(a, b, strict=True)) > sum(
            x * y for x, y in zip(a, c, strict=True)
        )
    finally:
        await embedder.close()


@pytest.mark.real_embedder
@pytest.mark.skipif(
    __import__("os").getenv("RUN_REAL_EMBEDDER") != "1", reason="manual CPU model test"
)
async def test_real_batch_matches_single() -> None:
    embedder = SentenceTransformerEmbedder(Settings(cache_embedding_workers=1))
    try:
        await embedder.start()
        texts = ["Some one-word samples", "HELLO\tworld", "A long sequence " * 120, "café 東京"]
        singles = [await embedder.embed(text) for text in texts]
        vectors = await asyncio.gather(*(embedder.embed(text) for text in texts))
        assert embedder.scheduler.counters["batches"] < len(texts) * 2
        for single, vector in zip(singles, vectors, strict=True):
            assert vector == pytest.approx(single, abs=2e-6)
        lru = EmbeddingLRU(embedder, 4)
        original = await lru.embed("HELLO\tworld")
        assert await lru.embed("  hello world  ") == original
        assert len(lru.values) == 1
        assert await embedder.embed("  hello world  ") == pytest.approx(original, abs=2e-6)
    finally:
        await embedder.close()


@pytest.mark.real_embedder
@pytest.mark.skipif(
    __import__("os").getenv("RUN_ONNX_FIDELITY") != "1", reason="manual ONNX comparison"
)
def test_real_onnx_fidelity_gate(tmp_path: Path) -> None:
    import json

    from scripts.diagnose_semantic_onnx import compare

    output = tmp_path / "onnx-fidelity.json"
    compare(output)
    trials = json.loads(output.read_text())["trials"]
    for trial in trials:
        assert len(trial["cosines"]) == 200
        assert all(math.isfinite(value) for value in trial["cosines"])
    assert all(trial["mean_cosine"] < 0.99 or trial["min_cosine"] < 0.97 for trial in trials), (
        "Re-evaluate backend adoption now that fidelity passes"
    )
