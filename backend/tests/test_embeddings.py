import asyncio
import math
import time
from typing import Any
from unittest.mock import patch

import pytest

from app.core.config import Settings
from app.services.embeddings import (
    EmbeddingLRU,
    FakeEmbedder,
    SentenceTransformerEmbedder,
    normalized,
)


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
    class Vector:
        def tolist(self) -> list[float]:
            return [1.0] * 384

    class Model:
        def __init__(self, *args: Any, **kw: Any) -> None:
            assert kw["local_files_only"] and kw["device"] == "cpu"

        def encode(self, *args: Any, **kw: Any) -> Vector:
            time.sleep(0.03)
            return Vector()

    class Torch:
        @staticmethod
        def set_num_threads(n: int) -> None:
            assert n == 1

    class Module:
        SentenceTransformer = Model

    embedder = SentenceTransformerEmbedder(
        settings.model_copy(update={"cache_embedding_workers": 1, "cache_embedding_queue_size": 1})
    )
    with pytest.raises(RuntimeError):
        embedder._encode("before startup")
    with patch("app.services.embeddings.importlib.import_module", side_effect=[Torch, Module]):
        await embedder.start()
    one = asyncio.create_task(embedder.embed("one"))
    two = asyncio.create_task(embedder.embed("two"))
    await asyncio.sleep(0.001)
    with pytest.raises(asyncio.QueueFull):
        await embedder.embed("full")
    one.cancel()
    await asyncio.gather(one, return_exceptions=True)
    assert embedder.pending == 2
    assert await two
    await asyncio.sleep(0.001)
    assert embedder.pending == 0 and len(embedder.latencies) == 2
    await embedder.close()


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
