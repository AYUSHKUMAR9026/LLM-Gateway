"""Paired happy-path execution diagnostic; excludes HTTP, auth and persistence."""

import argparse
import asyncio
import gc
import importlib.util
import json
import statistics
import time
from pathlib import Path

from app.providers.mock import MockProvider
from app.registry.models import ModelRegistry
from app.schemas.chat import ChatRequest, Message
from app.services.gateway import Gateway


async def main(phase2_source: Path, models_path: Path) -> None:
    spec = importlib.util.spec_from_file_location(
        "phase2_gateway", phase2_source / "app" / "services" / "gateway.py"
    )
    if spec is None or spec.loader is None:
        raise ValueError("Unable to load Phase 2 gateway")
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    registry = ModelRegistry.load(models_path)
    gateways: dict[str, Gateway] = {
        "phase2": baseline.Gateway(registry, {"mock": MockProvider()}),
        "phase3": Gateway(registry, {"mock": MockProvider()}),
    }
    request = ChatRequest(model="mock-echo", messages=[Message(role="user", content="benchmark")])
    trials: dict[str, list[dict[str, float]]] = {"phase2": [], "phase3": []}
    for pair in range(5):
        for name in ("phase2", "phase3") if pair % 2 == 0 else ("phase3", "phase2"):
            gateway = gateways[name]
            await gateway.complete(request)
            gc.collect()
            gate = asyncio.Semaphore(20)
            latencies: list[float] = []

            async def call(
                semaphore: asyncio.Semaphore = gate,
                samples: list[float] = latencies,
                service: Gateway = gateway,
            ) -> None:
                async with semaphore:
                    started = time.perf_counter()
                    response = await service.complete(request)
                    samples.append((time.perf_counter() - started) * 1000)
                    assert response.model == "mock-echo"

            started = time.perf_counter()
            await asyncio.gather(*(call() for _ in range(200)))
            trials[name].append(
                {
                    "mean_ms": statistics.mean(latencies),
                    "p50_ms": statistics.median(latencies),
                    "p95_ms": sorted(latencies)[189],
                    "requests_per_second": 200 / (time.perf_counter() - started),
                }
            )
    summary = {
        name: {key: statistics.median(row[key] for row in rows) for key in rows[0]}
        for name, rows in trials.items()
    }
    deltas = [
        b["mean_ms"] - a["mean_ms"] for a, b in zip(trials["phase2"], trials["phase3"], strict=True)
    ]
    difference = statistics.mean(deltas)
    margin = 2.776445 * statistics.stdev(deltas) / (5**0.5)
    print(
        json.dumps(
            {
                "requests_per_trial": 200,
                "concurrency": 20,
                "trials": trials,
                "summary": summary,
                "paired_mean_delta_ms": difference,
                "paired_delta_95pct_t_interval_ms": [difference - margin, difference + margin],
                "scope": (
                    "Phase 2 gateway source vs current; shared current mock/registry/schemas; "
                    "no HTTP, auth or persistence; five alternating pairs"
                ),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase2-source", type=Path, required=True)
    asyncio.run(
        main(
            parser.parse_args().phase2_source.resolve(),
            Path(__file__).resolve().parents[1] / "models.yaml",
        )
    )
