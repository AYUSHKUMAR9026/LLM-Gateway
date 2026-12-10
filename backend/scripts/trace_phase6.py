"""Benchmark-only timing hooks for the Phase 6 request path."""

import time
from contextvars import ContextVar
from typing import Any

CURRENT_TRACE: ContextVar[dict[str, Any] | None] = ContextVar("phase6_trace", default=None)


def install(cache: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    original_lookup = cache.lookup
    original_embed = cache.embedder.embed
    original_encode = cache.raw_embedder._encode
    original_submit = cache.raw_embedder.executor.submit

    async def lookup(result: Any) -> Any:
        row: dict[str, Any] = {"start": time.perf_counter()}
        token = CURRENT_TRACE.set(row)
        try:
            return await original_lookup(result)
        finally:
            row.update(end=time.perf_counter(), reason=result.reason, status=result.status)
            CURRENT_TRACE.reset(token)
            if result.policy.semantic and result.policy.lookup:
                rows.append(row)

    async def embed(text: str) -> Any:
        row = CURRENT_TRACE.get()
        if row is not None:
            row["embedding_start"] = time.perf_counter()
        result = await original_embed(text)
        if row is not None:
            row["vector_start"] = time.perf_counter()
        return result

    def submit(fn: Any, *args: Any, **kwargs: Any) -> Any:
        row = CURRENT_TRACE.get()
        if row is None or fn != original_encode:
            return original_submit(fn, *args, **kwargs)
        row["submitted"] = time.perf_counter()

        def infer() -> Any:
            row["inference_start"] = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                row["inference_end"] = time.perf_counter()

        def finished(future: Any) -> None:
            row["job_cancelled_before_start"] = future.cancelled()

        future = original_submit(infer)
        future.add_done_callback(finished)
        return future

    cache.lookup = lookup
    cache.embedder.embed = embed
    cache.raw_embedder.executor.submit = submit
    return rows
