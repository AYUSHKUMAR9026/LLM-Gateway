"""Isolated paired Phase 5.1/6 HTTP cache qualification, default command/lookup budgets."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]


def serve(args: argparse.Namespace) -> None:
    sys.path.insert(0, str(args.source))
    import uvicorn
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    from app.core.config import Settings
    from app.main import create_app
    from app.services.redis_metrics import CURRENT

    def count_query(*unused: Any) -> None:
        row = CURRENT.get()
        if row is not None:
            row._benchmark_queries = getattr(row, "_benchmark_queries", 0) + 1  # type: ignore[attr-defined]

    event.listen(Engine, "before_cursor_execute", count_query)

    config = Settings(**json.loads(args.config.read_text()))
    app = create_app(config)
    original = app.router.lifespan_context
    lag: list[float] = []

    @asynccontextmanager
    async def lifespan(application: Any) -> Any:
        async with original(application):

            async def monitor() -> None:
                while True:
                    before = time.perf_counter()
                    await asyncio.sleep(0.01)
                    lag.append(max(0.0, (time.perf_counter() - before - 0.01) * 1000))
                    if len(lag) > 10000:
                        del lag[:1000]

            task = asyncio.create_task(monitor())
            try:
                yield
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app.router.lifespan_context = lifespan

    async def drain() -> dict[str, Any]:
        metrics = app.state.redis_metrics
        for _ in range(1000):
            if all(row.completed for row in metrics.recent):
                break
            await asyncio.sleep(0.01)
        cache = getattr(app.state, "cache", None)
        if cache:
            await cache.flush()
        await app.state.usage_logger.flush()
        if os.getenv("P6_PROFILE") and profiler is not None:
            profiler.disable()
            profiler.dump_stats(os.environ["P6_PROFILE"])
            profiler.enable()
        snapshot = metrics.snapshot(1000)
        for item, row in zip(snapshot["recent_requests"], metrics.recent, strict=True):
            item["database_queries"] = getattr(row, "_benchmark_queries", 0)
        return {
            "metrics": snapshot,
            "cpu_seconds": time.process_time(),
            "loop_lag_ms": lag[-2000:],
            "cache": dict(cache.counters) if cache else {},
            "redis_cache": dict(cache.redis.counters) if cache else {},
            "redis_ledger": dict(app.state.redis.counters),
            "accounting": dict(app.state.limits.counters),
        }

    app.add_api_route("/_benchmark/drain", drain, methods=["POST"])
    from scripts.benchmark_phase51 import measurement_loop

    profiler = None
    if os.getenv("P6_PROFILE"):
        import cProfile

        profiler = cProfile.Profile()
        profiler.enable()
    with asyncio.Runner(loop_factory=measurement_loop) as runner:
        runner.run(
            uvicorn.Server(
                uvicorn.Config(
                    app, host="127.0.0.1", port=args.port, access_log=False, log_level="warning"
                )
            ).serve()
        )
    if profiler is not None:
        profiler.disable()
        profiler.dump_stats(os.environ["P6_PROFILE"])


async def load(client: Any, key: str, count: int, kind: str) -> dict[str, Any]:
    from scripts.benchmark_phase4 import summary

    gate = asyncio.Semaphore(20)
    samples = []
    started = time.perf_counter()

    async def request(index: int) -> None:
        payload = {
            "model": "bench",
            "messages": [{"role": "user", "content": "hello world"}],
            "temperature": 0.1,
            "max_tokens": 100,
        }
        if kind == "miss":
            unique = uuid4().hex
            payload["messages"] = [
                {"role": "system", "content": unique},
                {"role": "user", "content": unique},
            ]
        elif kind == "semantic":
            # Different exact hash, identical tokenization for both MiniLM and the fake.
            # Paraphrase quality is qualified separately; this isolates semantic-hit transport.
            payload["messages"] = [{"role": "user", "content": "hello  world"}]
        async with gate:
            before = time.perf_counter()
            headers = {"Authorization": "Bearer " + key}
            if kind == "semantic":
                # Keep a fail-open miss from changing subsequent requests into exact hits.
                headers["X-Gateway-Cache-Control"] = "no-store"
            response = await client.post("/v1/chat/completions", json=payload, headers=headers)
            samples.append(
                {
                    "latency_ms": (time.perf_counter() - before) * 1000,
                    "status": response.status_code,
                    "cache": response.headers.get("X-Gateway-Cache"),
                    "id": response.headers.get("X-Gateway-Request-ID"),
                    "enforced": response.headers.get("X-RateLimit-Limit-Requests") == "1000000",
                }
            )

    await asyncio.gather(*(request(i) for i in range(count)))
    elapsed = time.perf_counter() - started
    return {
        "samples": samples,
        "elapsed_seconds": elapsed,
        **summary([s["latency_ms"] for s in samples], elapsed),
    }


async def main(args: argparse.Namespace) -> None:
    from pydantic import SecretStr
    from sqlalchemy import text

    import scripts.benchmark_phase51 as worker
    from app.core.config import Settings
    from app.db.models import Base, Tenant
    from app.db.session import Database
    from app.registry.models import ModelRegistry
    from app.services.admin import AdminService

    worker.SCRIPT = SCRIPT
    raw: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "topology": args.topology,
        "platform": platform.platform(),
        "baseline_commit": "90976cc",
        "current_revision": os.getenv("P6_REVISION", "working-tree"),
        "trials": [],
        "notes": [
            "200 requests, concurrency20; paired t interval df4; same session alternating order",
            f"HTTP embedder: {args.embedder}; model performance separately",
            "Redis25ms; vector+embedding150ms; no timeout increases",
            "Semantic hits use whitespace variants with identical tokenization; not a quality test",
        ],
    }
    with tempfile.TemporaryDirectory() as folder_name:
        folder = Path(folder_name)
        models = folder / "models.yaml"
        models.write_text(
            json.dumps(
                {
                    "models": [
                        {
                            "name": "bench",
                            "provider": "mock",
                            "upstream_model": "echo",
                            "input_price_per_1m": "1",
                            "output_price_per_1m": "2",
                            "tier": "small",
                            "context_window": 8192,
                            "enabled": True,
                        }
                    ]
                }
            )
        )
        config = Settings(
            models_path=models,
            db_schema="bench6_" + uuid4().hex,
            redis_prefix="bench6_" + uuid4().hex,
            cache_redis_prefix="bench6_" + uuid4().hex,
            cache_embedder=args.embedder,
            log_level="CRITICAL",
            database_url=SecretStr(
                os.getenv(
                    "TEST_DATABASE_URL",
                    "postgresql+asyncpg://gateway:gateway-dev-password@127.0.0.1:55432/gateway_test",
                )
            ),
            admin_token=SecretStr("benchmark-admin-" + "a" * 32),
            key_hash_secret=SecretStr("benchmark-hash-" + "b" * 32),
            default_rpm=1000000,
            default_tpm=1000000,
        )
        db = Database(config)
        path = folder / "config.json"

        async def run(source: Path, mode: str, kind: str, delay: int) -> dict[str, Any]:
            async with db.sessions.begin() as session:
                tenant = await session.get(Tenant, key.tenant_id)
                assert tenant is not None
                tenant.cache_mode = mode
            config.mock_latency_ms = delay
            values = config.model_dump(mode="json")
            for name in (
                "database_url",
                "redis_url",
                "cache_redis_url",
                "admin_token",
                "key_hash_secret",
            ):
                values[name] = getattr(config, name).get_secret_value()
            path.write_text(json.dumps(values))
            # Model import/warm-up is startup work, excluded from request measurements.
            async with worker.servers(source, path, readiness_attempts=4800) as clients:
                client = clients[0]
                for _ in range(3):
                    await load(
                        client, key.key, 1, "exact" if kind in ("exact", "semantic") else "miss"
                    )
                    await client.post("/_benchmark/drain")
                if kind == "semantic":
                    await load(client, key.key, 1, "semantic")
                    await client.post("/_benchmark/drain")
                if kind in ("exact", "semantic"):
                    await load(client, key.key, 20, kind)
                    await client.post("/_benchmark/drain")
                before = (await client.post("/_benchmark/drain")).json()
                result = await load(client, key.key, 200, kind)
                after = (await client.post("/_benchmark/drain")).json()
                wanted = {s["id"] for s in result["samples"]}
                rows = [r for r in after["metrics"]["recent_requests"] if r["request_id"] in wanted]
                result.update(
                    {
                        "before": before,
                        "after": after,
                        "cpu_ms_per_request": (after["cpu_seconds"] - before["cpu_seconds"]) * 5,
                        "redis_calls_per_request": statistics.mean(
                            r["command_count"] for r in rows
                        ),
                        "db_queries_per_request": statistics.mean(
                            r.get("database_queries", 0) for r in rows
                        ),
                        "fail_open_events": after["accounting"].get("skipped_rate_accounting", 0)
                        - before["accounting"].get("skipped_rate_accounting", 0),
                        "cache_redis_errors": after["redis_cache"].get("errors", 0)
                        - before["redis_cache"].get("errors", 0),
                        "cache_counts": {
                            label: sum(s["cache"] == label for s in result["samples"])
                            for label in (None, "skip", "miss", "hit-exact", "hit-semantic")
                        },
                        "client_errors": sum(s["status"] != 200 for s in result["samples"]),
                    }
                )
                return result

        try:
            async with db.engine.begin() as connection:
                await connection.execute(text(f'CREATE SCHEMA "{config.db_schema}"'))
                await connection.run_sync(Base.metadata.create_all)
            key = await AdminService(db.sessions, config, ModelRegistry.load(models)).seed()
            async with db.sessions.begin() as session:
                tenant = await session.get(Tenant, key.tenant_id)
                assert tenant is not None
                from decimal import Decimal

                tenant.monthly_budget = Decimal("100000")
            if args.probe:
                raw["probe"] = await run(ROOT, "semantic", "miss", 0)
                return
            # Baseline and current both exercise the ledger; cold initialization excluded by warmup.
            for case in () if args.hits_only else ("disabled", "miss"):
                for pair in range(5):
                    order = ["baseline", "current"] if pair % 2 == 0 else ["current", "baseline"]
                    for phase in order:
                        result = await run(
                            args.baseline if phase == "baseline" else ROOT,
                            "off" if phase == "baseline" or case == "disabled" else "semantic",
                            "miss",
                            0,
                        )
                        raw["trials"].append({"case": case, "pair": pair, "phase": phase, **result})
                        args.output.write_text(json.dumps(raw, indent=2))
                        print(
                            case,
                            pair,
                            phase,
                            round(result["mean_ms"], 3),
                            result["fail_open_events"],
                            flush=True,
                        )
            raw["hits"] = []
            for delay in (0, 50):
                for kind in ("miss", "exact", "semantic"):
                    result = await run(ROOT, "semantic", kind, delay)
                    raw["hits"].append({"delay_ms": delay, "kind": kind, **result})
                    args.output.write_text(json.dumps(raw, indent=2))
                    print("hit", delay, kind, round(result["mean_ms"], 3), flush=True)
            raw["paired"] = {}
            for case in () if args.hits_only else ("disabled", "miss"):
                differences = [
                    next(
                        t["mean_ms"]
                        for t in raw["trials"]
                        if t["case"] == case and t["pair"] == i and t["phase"] == "current"
                    )
                    - next(
                        t["mean_ms"]
                        for t in raw["trials"]
                        if t["case"] == case and t["pair"] == i and t["phase"] == "baseline"
                    )
                    for i in range(5)
                ]
                delta = statistics.mean(differences)
                half = 2.776 * statistics.stdev(differences) / (5**0.5)
                raw["paired"][case] = {
                    "differences_ms": differences,
                    "mean_ms": delta,
                    "interval95_ms": [delta - half, delta + half],
                }
        finally:
            raw["finished_at"] = datetime.now(UTC).isoformat()
            args.output.write_text(json.dumps(raw, indent=2))
            async with db.engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{config.db_schema}" CASCADE'))
            await db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--hits-only", action="store_true")
    parser.add_argument("--embedder", choices=["fake", "sentence-transformers"], default="fake")
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--topology", choices=["A", "B"], default="B")
    parser.add_argument("--output", type=Path, default=ROOT / "benchmark-phase6.json")
    args = parser.parse_args()
    if args.serve:
        serve(args)
    else:
        from scripts.benchmark_phase51 import measurement_loop

        assert args.baseline is not None
        args.baseline = args.baseline.resolve()
        with asyncio.Runner(loop_factory=measurement_loop) as runner:
            runner.run(main(args))
