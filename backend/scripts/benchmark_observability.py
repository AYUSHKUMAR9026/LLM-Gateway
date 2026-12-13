"""Paired Topology A observability measurements. Run alone on native Linux storage."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any
from uuid import uuid4

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]


def serve(args: argparse.Namespace) -> None:
    sys.path.insert(0, str(args.source))
    import uvicorn

    from app.core.config import Settings
    from app.main import create_app

    data = json.loads(args.config.read_text())
    capture = data.pop("capture_stages", False)
    stages: list[list[float]] = []
    overheads: list[float] = []
    operations: Counter[str] = Counter()
    if capture:
        from app.observability.metrics import Child
        from app.observability.observer import Observer
        from app.observability.timing import Timing

        original_finish = Timing.finish

        def finish(self: Any) -> None:
            original_finish(self)
            if self.execute > 0 or self.cache_lookup > 0:
                stages.append(list(self.durations))

        Timing.finish = finish  # type: ignore[method-assign]
        original_request = Observer.request

        def observed_request(self: Any, accounting: Any) -> None:
            if accounting is not None:
                attempts = accounting.execution.attempts if accounting.execution else ()
                overheads.append(
                    max(
                        0,
                        time.perf_counter()
                        - accounting.started
                        - sum(attempt.latency_ms for attempt in attempts) / 1000,
                    )
                )
            original_request(self, accounting)

        Observer.request = observed_request  # type: ignore[method-assign]
        for name in ("inc", "dec", "observe", "set"):
            original = getattr(Child, name)

            def measured(self: Any, *values: Any, _fn: Any = original, _name: str = name) -> None:
                operations[_name] += 1
                _fn(self, *values)

            setattr(Child, name, measured)
    app = create_app(Settings(**data))

    async def snapshot(reset: bool = False) -> dict[str, Any]:
        await app.state.usage_logger.flush()
        await app.state.cache.flush()
        result: dict[str, Any] = {
            "ledger": dict(app.state.redis.counters),
            "redis_guard_open": time.monotonic() < app.state.redis.blocked_until,
            "stages": list(stages),
            "operations": dict(operations),
            "gateway_overhead_seconds": list(overheads),
        }
        if capture and hasattr(app.state, "prometheus"):
            result["metrics"] = [
                {"name": s.name, "labels": s.labels, "value": s.value}
                for family in app.state.prometheus.exposition_registry.collect()
                for s in family.samples
                if s.name.endswith(("_sum", "_count"))
            ]
        if reset:
            stages.clear()
            overheads.clear()
            operations.clear()
        return result

    app.add_api_route("/_bench/snapshot", snapshot, methods=["POST"])
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, log_level="critical")


def summary(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    return {
        "mean_ms": statistics.mean(samples),
        "p50_ms": statistics.median(samples),
        "p95_ms": ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))],
    }


def difference(pairs: list[float]) -> dict[str, Any]:
    mean = statistics.mean(pairs)
    margin = 2.776445105 * statistics.stdev(pairs) / len(pairs) ** 0.5
    return {
        "mean_ms": mean,
        "ci95_ms": [mean - margin, mean + margin],
        "pair_differences_ms": pairs,
        "method": "Student t on five paired trial means, df=4",
    }


async def run(args: argparse.Namespace) -> None:
    sys.path.insert(0, str(ROOT))
    import httpx
    from pydantic import SecretStr
    from sqlalchemy import text

    from app.core.config import Settings
    from app.db.models import Base, Tenant
    from app.db.session import Database
    from app.registry.models import ModelRegistry
    from app.schemas.admin import KeyCreate, TenantCreate
    from app.services.admin import AdminService
    from scripts import benchmark_phase51 as workers

    workers.SCRIPT = SCRIPT
    report: dict[str, Any] = {
        "topology": "A",
        "platform": platform.platform(),
        "baseline": args.baseline_revision,
        "harness_sha256": hashlib.sha256(SCRIPT.read_bytes()).hexdigest(),
        "revision": args.revision,
        "trials": [],
        "notes": [
            "Single generator and API subprocess in one Linux container; Compose DB/Redis.",
            "Default timeouts, mock zero latency, 200 requests, concurrency 20, five pairs.",
            "Stage capture and operation counting enabled only in separate diagnostic trials.",
        ],
    }

    def save() -> None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2))

    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        models = folder / "models.json"
        models.write_text(
            json.dumps(
                {
                    "models": [
                        {
                            "name": tier,
                            "tier": tier,
                            "provider": "mock",
                            "upstream_model": tier,
                            "enabled": True,
                            "context_window": 32000,
                            "input_price_per_1m": 1,
                            "output_price_per_1m": 2,
                            "deployments": [
                                {
                                    "id": "bench-" + tier,
                                    "provider": "mock",
                                    "upstream_model": tier,
                                    "mock": {"outputs": ["5"], "latency_ms": 0},
                                }
                            ],
                        }
                        for tier in ("small", "medium", "powerful")
                    ]
                }
            )
        )
        config = Settings(
            models_path=models,
            database_url=SecretStr(os.environ["TEST_DATABASE_URL"]),
            db_schema="obs_" + uuid4().hex,
            redis_prefix="obs_" + uuid4().hex,
            cache_redis_prefix="obs_" + uuid4().hex,
            cache_embedder="fake",
            mock_latency_ms=0,
            log_level="CRITICAL",
            default_rpm=1000000,
            default_tpm=10000000,
            metrics_mode="route",
            metrics_token=SecretStr("benchmark-metrics-token"),
        )
        database = Database(config)
        path = folder / "settings.json"
        values = config.model_dump(mode="json", exclude_none=True)
        for name in (
            "database_url",
            "redis_url",
            "cache_redis_url",
            "admin_token",
            "key_hash_secret",
            "metrics_token",
        ):
            values[name] = getattr(config, name).get_secret_value()
        try:
            async with database.engine.begin() as connection:
                await connection.execute(text(f'CREATE SCHEMA "{config.db_schema}"'))
                await connection.run_sync(Base.metadata.create_all)
            service = AdminService(database.sessions, config, ModelRegistry.load(models))
            tenant = await service.create_tenant(TenantCreate(name="Benchmark", slug="benchmark"))
            key = await service.create_key(tenant.id, KeyCreate(name="benchmark"))
            headers = {"Authorization": "Bearer " + key.key, "X-Gateway-Route-Tier": "small"}

            async def load(
                client: httpx.AsyncClient, case: str, count: int = 200, scrape: bool = False
            ) -> dict[str, Any]:
                gate = asyncio.Semaphore(20)
                samples: list[dict[str, Any]] = []
                scrape_ms: list[float] = []
                stop = asyncio.Event()

                async def scraping() -> None:
                    while not stop.is_set():
                        began = time.perf_counter()
                        r = await client.get(
                            "/metrics", headers={"Authorization": "Bearer benchmark-metrics-token"}
                        )
                        assert r.status_code == 200
                        scrape_ms.append((time.perf_counter() - began) * 1000)
                        try:
                            await asyncio.wait_for(stop.wait(), args.scrape_interval)
                        except TimeoutError:
                            pass

                async def one(index: int) -> None:
                    async with gate:
                        began = time.perf_counter()
                        r = await client.post(
                            "/v1/chat/completions",
                            headers=headers,
                            json={
                                "model": "small" if case in ("explicit", "cache_hit") else "auto",
                                "messages": [{"role": "user", "content": "Calculate 2+3"}],
                                "temperature": 0,
                                "max_tokens": 100,
                            },
                        )
                        samples.append(
                            {
                                "latency_ms": (time.perf_counter() - began) * 1000,
                                "status": r.status_code,
                                "cache": r.headers.get("X-Gateway-Cache"),
                                "cascade": r.headers.get("X-Gateway-Cascade"),
                            }
                        )

                task = asyncio.create_task(scraping()) if scrape else None
                began = time.perf_counter()
                try:
                    await asyncio.gather(*(one(i) for i in range(count)))
                finally:
                    elapsed = time.perf_counter() - began
                    stop.set()
                    if task:
                        await task
                return {
                    **summary([s["latency_ms"] for s in samples]),
                    "samples": samples,
                    "throughput": count / elapsed,
                    "scrape_ms": scrape_ms,
                }

            async def trial(
                case: str, variant: str, capture: bool = False, scrape: bool = False
            ) -> dict[str, Any]:
                values["metrics_enabled"] = variant == "on"
                values["capture_stages"] = capture
                path.write_text(json.dumps(values))
                async with database.sessions.begin() as session:
                    row = await session.get(Tenant, tenant.id)
                    assert row
                    row.routing_mode = "on"
                    row.cascade_mode = "on" if case == "cascade_accept" else "off"
                    row.cache_mode = "exact" if case == "cache_hit" else "off"
                source = args.baseline if variant == "phase9" else ROOT
                async with workers.servers(source, path) as clients:
                    client = clients[0]
                    warmups = []
                    previous = (await client.post("/_bench/snapshot?reset=true")).json()
                    for _ in range(10):
                        warm = await load(client, case, 40)
                        before = (await client.post("/_bench/snapshot?reset=true")).json()
                        healthy = not before["redis_guard_open"] and all(
                            before["ledger"].get(code, 0) == previous["ledger"].get(code, 0)
                            for code in ("errors", "guard_skips")
                        )
                        warmups.append(
                            {
                                "healthy": healthy,
                                "ledger": before["ledger"],
                                "samples": warm["samples"],
                            }
                        )
                        if healthy:
                            break
                        previous = before
                        await asyncio.sleep(config.redis_cooldown_seconds + 0.05)
                    measured = await load(client, case, scrape=scrape)
                    after = (await client.post("/_bench/snapshot")).json()
                    measured["redis_errors"] = after["ledger"].get("errors", 0) - before[
                        "ledger"
                    ].get("errors", 0)
                    measured["warmups"] = warmups
                    measured["valid"] = (
                        healthy
                        and not after["redis_guard_open"]
                        and after["ledger"].get("guard_skips", 0)
                        == before["ledger"].get("guard_skips", 0)
                        and measured["redis_errors"] == 0
                    ) and all(
                        s["status"] == 200
                        and (case != "cache_hit" or s["cache"] == "hit-exact")
                        and (case != "cascade_accept" or s["cascade"] == "accepted")
                        for s in measured["samples"]
                    )
                    measured["diagnostics"] = after if capture else {"ledger": after["ledger"]}
                    return measured

            for case in args.cases:
                members: dict[tuple[int, str], dict[str, Any]] = {}
                if args.part != "diagnostic":
                    for pair in range(5):
                        order = (
                            ("phase9", "off", "on") if pair % 2 == 0 else ("on", "off", "phase9")
                        )
                        for variant in order:
                            measured = await trial(case, variant)
                            measured.update(case=case, pair=pair, variant=variant)
                            members[pair, variant] = measured
                            report["trials"].append(measured)
                            save()
                    for left, right in (("phase9", "off"), ("phase9", "on"), ("off", "on")):
                        report.setdefault("paired", {}).setdefault(case, {})[
                            left + "_vs_" + right
                        ] = difference(
                            [
                                members[pair, right]["mean_ms"] - members[pair, left]["mean_ms"]
                                for pair in range(5)
                            ]
                        )
                    scrape_trials = []
                    scrape_differences = []
                    for pair in range(5):
                        observed = {}
                        for enabled in (False, True) if pair % 2 == 0 else (True, False):
                            measured = await trial(case, "on", scrape=enabled)
                            measured.update(pair=pair, scraped=enabled)
                            observed[enabled] = measured
                            scrape_trials.append(measured)
                        scrape_differences.append(
                            observed[True]["mean_ms"] - observed[False]["mean_ms"]
                        )
                    report.setdefault("scraping", {})[case] = {
                        "interval_seconds": args.scrape_interval,
                        "trials": scrape_trials,
                        "paired": difference(scrape_differences),
                    }
                    save()
                report.setdefault("stage_trials", {})[case] = await trial(case, "on", capture=True)
                save()
        finally:
            async with database.engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{config.db_schema}" CASCADE'))
            await database.close()
    save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--scrape-interval", type=float, default=15.0)
    parser.add_argument("--part", choices=("all", "diagnostic"), default="all")
    parser.add_argument(
        "--cases", nargs="+", default=["explicit", "auto", "cache_hit", "cascade_accept"]
    )
    parser.add_argument("--source", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--baseline-revision", default="18881e9")
    parser.add_argument("--revision", default="working-tree")
    parser.add_argument(
        "--output", type=Path, default=Path("eval/reports/observability/benchmark.json")
    )
    args = parser.parse_args()
    if args.serve:
        serve(args)
    else:
        asyncio.run(run(args))
