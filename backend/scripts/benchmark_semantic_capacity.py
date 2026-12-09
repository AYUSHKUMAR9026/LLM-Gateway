"""Measure real short-text embedding throughput and queue latency."""

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.services.embeddings import SentenceTransformerEmbedder


async def measure(output: Path, count: int) -> None:
    engine = SentenceTransformerEmbedder(Settings())
    result: dict[str, Any] = {"trials": []}
    try:
        await engine.start()
        for concurrency in (1, 5, 20):
            gate = asyncio.Semaphore(concurrency)
            samples: list[float] = []

            async def embed(
                index: int, gate: asyncio.Semaphore = gate, samples: list[float] = samples
            ) -> None:
                async with gate:
                    began = time.perf_counter()
                    await engine.embed(f"How can I reset password for account number {index}?")
                    samples.append((time.perf_counter() - began) * 1000)

            began = time.perf_counter()
            await asyncio.gather(*(embed(i) for i in range(count)))
            elapsed = time.perf_counter() - began
            ranked = sorted(samples)
            result["trials"].append(
                {
                    "concurrency": concurrency,
                    "mean_ms": statistics.mean(samples),
                    "p50_ms": statistics.median(samples),
                    "p95_ms": ranked[int(len(ranked) * 0.95)],
                    "texts_per_second": count / elapsed,
                    "samples_ms": samples,
                }
            )
            await asyncio.to_thread(output.write_text, json.dumps(result, indent=2))
            print(concurrency, round(count / elapsed, 2), flush=True)
    finally:
        await engine.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--count", type=int, default=200)
    arguments = parser.parse_args()
    asyncio.run(measure(arguments.output, arguments.count))
