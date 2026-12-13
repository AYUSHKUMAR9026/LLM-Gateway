"""Synthetic tenant scrape scaling and metric-operation microbenchmark; no providers."""

import asyncio
import json
import statistics
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from prometheus_client import ProcessCollector

from app.observability.metrics import NULL, Child, Metrics
from app.observability.middleware import bind_http
from app.observability.observer import Observer
from app.observability.runtime import Exposure


async def main() -> None:
    result: dict[str, Any] = {
        "notes": [
            "Synthetic continuously updating tenant counters, ASGI scrape with threaded rendering.",
            "30 scrapes per case; synthetic tenants and counter updates only.",
            "uncapped means maximum=500, subject to the global series budget.",
        ]
    }
    metrics = Metrics()
    latency = metrics.bind("event_loop_lag_seconds")
    inflight = metrics.bind("http_inflight")
    operations: tuple[tuple[str, Callable[[], None]], ...] = (
        ("counter", metrics.bind("metrics_errors").inc),
        ("histogram", lambda: latency.observe(0.01)),
        ("gauge", lambda: inflight.set(1)),
        ("noop", NULL.inc),
    )
    for name, operation in operations:
        observations = []
        for _ in range(5):
            began = time.perf_counter()
            for _ in range(100000):
                operation()
            observations.append((time.perf_counter() - began) * 10)
        result.setdefault("microseconds_per_operation", {})[name] = {
            "mean": statistics.mean(observations),
            "samples": observations,
            "operations_per_sample": 100000,
        }
    for count in (10, 50, 500):
        for mode in ("disabled", "capped", "uncapped"):
            metrics = Metrics()
            observer = Observer(metrics, ["mock"], [("mock", "mock", "mock")])
            bind_http(
                metrics, {"/v1/chat/completions", "/v1/models", "/healthz", "/readyz", "other"}
            )
            ProcessCollector(registry=metrics.exposition_registry)
            if mode != "disabled":
                observer.configure_tenants(
                    [f"tenant-{i}" for i in range(count)], 50 if mode == "capped" else 500
                )
            children = [
                metrics.bind("tenant_requests", f"tenant-{i}")
                if mode != "disabled"
                else metrics.bind("prompt_tokens", "mock")
                for i in range(count)
            ]
            stop = asyncio.Event()

            async def load(stop: asyncio.Event = stop, children: list[Child] = children) -> None:
                while not stop.is_set():
                    for child in children:
                        child.inc()
                    await asyncio.sleep(0.001)

            task = asyncio.create_task(load())
            durations, sizes = [], []
            try:
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=Exposure(metrics)), base_url="http://test"
                ) as client:
                    for _ in range(30):
                        began = time.perf_counter()
                        response = await client.get("/metrics")
                        response.raise_for_status()
                        durations.append((time.perf_counter() - began) * 1000)
                        sizes.append(len(response.content))
            finally:
                stop.set()
                await task
            result.setdefault("scrapes", []).append(
                {
                    "tenants": count,
                    "mode": mode,
                    "series": sum(len(f.samples) for f in metrics.exposition_registry.collect()),
                    "bound_series": sum(len(f.samples) for f in metrics.registry.collect()),
                    "payload_bytes": max(sizes),
                    "raw_ms": durations,
                    "p50_ms": statistics.median(durations),
                    "p95_ms": sorted(durations)[28],
                    "metrics_errors": metrics.registry.get_sample_value(
                        "llmgw_metrics_errors_total"
                    ),
                }
            )
    path = Path("eval/reports/observability/scrape-micro.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(path.write_text, json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
