"""Diagnose cold versus primed admission with optional optimizations disabled."""

import argparse
import asyncio
import os
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI

from app.main import create_app
from scripts.performance import REPORTS, SEED, WorkItem, evidence, paired_order, trace, write_json
from scripts.performance_http import (
    CONTAINER,
    MODES,
    Upstream,
    benchmark_configuration,
    records,
    serve,
    setup,
    summary,
    window,
)


async def run(output: Path) -> None:
    count, concurrency, priming_count = 300, 20, 10
    report = evidence(
        "admission-prime-diagnostic",
        "B" if CONTAINER else "A",
        {
            "seed": SEED,
            "measured_requests": count,
            "concurrency": concurrency,
            "priming_requests": priming_count,
            "mock_latency_ms": 50,
            "pairs": 5,
            "redis_timeout_ms": 25,
            "baseline_state": "cold tenants with connections warm",
            "candidate_state": "same measured tenants primed with separate prompts",
        },
    )
    if CONTAINER:
        report.update(
            commit=os.environ["PERFORMANCE_COMMIT"],
            tracked_tree_clean=os.environ.get("PERFORMANCE_TREE_CLEAN") == "1",
        )
    report["trials"] = []
    workload = trace(SEED, "exact-0", count)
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
                await asyncio.sleep(1)
                for pair, order in enumerate(paired_order(SEED, 5)):
                    for arm in order:
                        trial = await probe(app, client, workload, concurrency, priming_count, arm)
                        report["trials"].append({"pair": pair, "arm": arm, **trial})
                        write_json(output, report)


async def probe(
    app: FastAPI,
    client: httpx.AsyncClient,
    workload: list[WorkItem],
    concurrency: int,
    count: int,
    arm: str,
) -> dict[str, Any]:
    identities, keys = await setup(app, client, MODES["basic"], ("a", "b"))
    if arm == "candidate":
        warm_keys = keys
    else:
        _, warm_keys = await setup(app, client, MODES["basic"], ("a", "b"))
    warm_items = trace(SEED + 1, "exact-0", count)
    for index, item in enumerate(warm_items):
        item["tenant"] = "b" if index % 2 else "a"
    warm, _ = await window(client, warm_items, warm_keys, "powerful", 2, None)
    metrics = app.state.redis_metrics
    before = metrics.commands.copy()
    admission = app.state.limits.counters.copy()
    samples, seconds = await window(
        client, workload, keys, "powerful", concurrency, app, identities
    )
    result = summary(samples, seconds)
    result.update(
        accounting=await records(app, identities, samples),
        redis_commands=dict(metrics.commands - before),
        admission_counters=dict(app.state.limits.counters - admission),
        warmup_failures=[row for row in warm if not row["valid_response"]],
        samples=samples,
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=REPORTS / "raw" / "admission-prime.json")
    args = parser.parse_args()
    asyncio.run(run(args.output))


if __name__ == "__main__":
    main()
