"""Manual CPU worker control using UUID prompts, with admission deliberately bypassed."""

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path
from uuid import uuid4

from app.core.config import Settings
from app.services.embeddings import SentenceTransformerEmbedder, available_cpus


async def main(output: Path) -> None:
    results = []
    for workers in (17, 4, 2, 1, 1, 2, 4, 17):
        embedder = SentenceTransformerEmbedder(Settings(cache_embedding_workers=workers))
        gate = asyncio.Semaphore(5)
        latencies: list[float] = []

        async def job(
            gate: asyncio.Semaphore = gate,
            model: SentenceTransformerEmbedder = embedder,
            samples: list[float] = latencies,
        ) -> None:
            async with gate:
                began = time.perf_counter()
                await model.embed(uuid4().hex)
                samples.append((time.perf_counter() - began) * 1000)

        try:
            await embedder.start()
            began = time.perf_counter()
            await asyncio.gather(*(job() for _ in range(100)))
            results.append(
                {
                    "workers": workers,
                    "samples_ms": latencies,
                    "mean_ms": statistics.mean(latencies),
                    "p95_ms": sorted(latencies)[95],
                    "texts_per_second": 100 / (time.perf_counter() - began),
                    "batch_ms": list(embedder.scheduler.inference_ms),
                    "per_text_ms": list(embedder.scheduler.per_text_ms),
                }
            )
        finally:
            await embedder.close()
        await asyncio.to_thread(
            output.write_text,
            json.dumps({"available_cpus": available_cpus(), "trials": results}, indent=2),
        )
        print(workers, results[-1]["mean_ms"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(main(parser.parse_args().output))
