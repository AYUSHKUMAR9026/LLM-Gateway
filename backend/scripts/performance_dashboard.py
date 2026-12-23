"""Paired proxy measurements with authenticated dashboard endpoint readers."""

import argparse
import asyncio
import os
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from sqlalchemy import text

from app.main import create_app
from scripts.performance import (
    CLOCK_DRIFT_LIMIT,
    PRIMARY_PAIRS,
    REPORTS,
    SEED,
    evidence,
    paired_order,
    percentiles,
    trace,
    write_json,
)
from scripts.performance_http import (
    CONTAINER,
    MODES,
    Upstream,
    benchmark_configuration,
    paired_metrics,
    serve,
    setup,
    summary,
    window,
)
from scripts.performance_load import resource_sample

READS = {
    "overview-two-continuous": ("/admin/overview",),
    "analytics-aggressive": (
        "/admin/overview",
        "/admin/requests?limit=50",
        "/admin/timeseries",
        "/admin/savings",
        "/admin/distribution",
    ),
    "overview-two-ui-cadence": ("/admin/overview",),
}


async def dashboard_resources(app: FastAPI) -> dict[str, Any]:
    resources = await resource_sample(app)
    metrics = app.state.prometheus
    resources["prometheus"] = {
        sample.name: sample.value
        for name in ("db_acquire_seconds", "event_loop_lag_seconds", "db_pool_waiting")
        for family in metrics.families[name].collect()
        for sample in family.samples
        if not sample.name.endswith("_created")
    }
    async with app.state.database.sessions() as session:
        age = await session.scalar(
            text(
                "SELECT EXTRACT(EPOCH FROM clock_timestamp()-completed_at) "
                "FROM dashboard_rollup_state WHERE id=1"
            )
        )
    resources["rollup_age_seconds"] = float(age) if age is not None else None
    return resources


async def polling(
    client: httpx.AsyncClient,
    stopped: asyncio.Event,
    paths: tuple[str, ...],
    values: dict[str, list[float]],
    failures: list[int],
    cadence: int,
) -> None:
    while not stopped.is_set():
        for path in paths:
            before = time.perf_counter()
            response = await client.get(path)
            values[path].append((time.perf_counter() - before) * 1000)
            if not response.is_success:
                failures.append(response.status_code)
        if cadence:
            try:
                await asyncio.wait_for(stopped.wait(), timeout=cadence)
            except TimeoutError:
                pass


async def run(output: Path, pairs: int, requests: int, concurrency: int) -> None:
    report = evidence(
        "dashboard-impact",
        "B" if CONTAINER else "A",
        {
            "pairs_requested": pairs,
            "requests_per_window": requests,
            "concurrency": concurrency,
            "mock_latency_ms": 50,
            "rollup_interval_seconds": 60,
            "pollers": 2,
            "polling_transport": "backend dashboard routes over HTTP",
        },
    )
    if CONTAINER:
        report.update(
            commit=os.environ["PERFORMANCE_COMMIT"],
            tracked_tree_clean=os.environ.get("PERFORMANCE_TREE_CLEAN") == "1",
        )
    report["cases"] = []
    items = trace(SEED, "exact-0", requests)
    with benchmark_configuration() as config:
        mock = Upstream(50)
        async with serve(mock.app()) as upstream:
            config.openai_base_url = upstream + "/v1"
            app = create_app(config)
            async with (
                serve(app) as url,
                httpx.AsyncClient(base_url=url, trust_env=False) as client,
            ):
                (await client.get("/readyz")).raise_for_status()
                auth = {"Authorization": "Bearer " + config.admin_token.get_secret_value()}
                for label, paths in READS.items():
                    case: dict[str, Any] = {"polling": label, "paths": paths, "trials": []}
                    report["cases"].append(case)
                    for pair, order in enumerate(paired_order(SEED, pairs)):
                        for arm in order:
                            _, headers = await setup(app, client, MODES["basic"], ("a", "b"))
                            warm, warm_seconds = await window(
                                client,
                                trace(SEED + 1, "exact-0", 10),
                                headers,
                                "powerful",
                                2,
                                None,
                            )
                            fixed: dict[str, list[float]] = defaultdict(list)
                            failures: list[int] = []
                            stop = asyncio.Event()
                            async with httpx.AsyncClient(
                                base_url=url, headers=auth, trust_env=False
                            ) as readers:
                                tasks = (
                                    [
                                        asyncio.create_task(
                                            polling(
                                                readers,
                                                stop,
                                                paths,
                                                fixed,
                                                failures,
                                                30 if label == "overview-two-ui-cadence" else 0,
                                            )
                                        )
                                        for _ in range(2)
                                    ]
                                    if arm == "candidate"
                                    else []
                                )
                                try:
                                    before = await dashboard_resources(app)
                                    started_utc = datetime.now(UTC)
                                    data, seconds = await window(
                                        client, items, headers, "powerful", concurrency, None
                                    )
                                    ended_utc = datetime.now(UTC)
                                    after = await dashboard_resources(app)
                                finally:
                                    stop.set()
                                    await asyncio.gather(*tasks)
                            result = summary(data, seconds)
                            drift = abs((ended_utc - started_utc).total_seconds() - seconds)
                            result.update(
                                pair=pair,
                                arm=arm,
                                valid=not failures
                                and all(row["valid_response"] for row in warm)
                                and drift <= CLOCK_DRIFT_LIMIT,
                                started_utc=started_utc.isoformat(),
                                ended_utc=ended_utc.isoformat(),
                                clock_drift_seconds=drift,
                                warmup_seconds=warm_seconds,
                                samples=data,
                                read_samples_ms=dict(fixed),
                                read_latency_ms={
                                    path: percentiles(values) for path, values in fixed.items()
                                },
                                read_errors=failures,
                                resource_before=before,
                                resource_after=after,
                            )
                            case["trials"].append(result)
                            case["paired"] = paired_metrics(case["trials"])
                            write_json(output, report)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", default=PRIMARY_PAIRS, type=int, choices=range(1, 21))
    parser.add_argument("--requests", default=200, type=int)
    parser.add_argument("--concurrency", default=20, type=int)
    parser.add_argument("--output", default=REPORTS / "dashboard-impact.json", type=Path)
    args = parser.parse_args()
    asyncio.run(run(args.output, args.pairs, args.requests, args.concurrency))


if __name__ == "__main__":
    main()
