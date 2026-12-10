"""Measure real short-text embedding throughput and queue latency."""

import argparse
import asyncio
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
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


def paired(output: Path, count: int, baseline: Path) -> None:
    script = Path(__file__).resolve()
    current = script.parents[1]
    configurations = [
        ("phase6", baseline.resolve(), {}),
        ("single", current, {"CACHE_EMBED_BATCH_MAX": "1", "CACHE_EMBED_BATCH_WINDOW_MS": "0"}),
        ("batch", current, {}),
    ]
    report: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "logical_cpus": os.cpu_count(),
        "texts_per_concurrency_per_trial": count,
        "trials": [],
    }
    for name in ("cpu.max", "cpuset.cpus.effective", "memory.max"):
        limit = Path("/sys/fs/cgroup") / name
        if limit.exists():
            report[name] = limit.read_text().strip()
    with tempfile.TemporaryDirectory() as work:
        trial_file = Path(work) / "trial.json"
        for pair in range(5):
            order = list(reversed(configurations)) if pair % 2 else configurations
            for label, source, overrides in order:
                subprocess.run(
                    [
                        sys.executable,
                        str(script),
                        "--output",
                        str(trial_file),
                        "--count",
                        str(count),
                    ],
                    cwd=source,
                    env={**os.environ, **overrides, "PYTHONPATH": str(source)},
                    check=True,
                )
                report["trials"].append(
                    {"pair": pair, "configuration": label, **json.loads(trial_file.read_text())}
                )
                output.write_text(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--count", type=int, default=200)
    parser.add_argument("--baseline", type=Path, help="Phase 6 backend directory for five pairs")
    arguments = parser.parse_args()
    if arguments.baseline:
        paired(arguments.output, arguments.count, arguments.baseline)
    else:
        asyncio.run(measure(arguments.output, arguments.count))
