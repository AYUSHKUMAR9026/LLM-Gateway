"""Isolated paired Phase 5.1/6 HTTP cache qualification, default command/lookup budgets."""

from __future__ import annotations

import argparse
import asyncio
import gc
import json
import os
import platform
import random
import statistics
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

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
    collections_ms: list[tuple[int, float]] = []
    gc_start = 0.0

    def observe_collection(phase: str, info: dict[str, int]) -> None:
        nonlocal gc_start
        if phase == "start":
            gc_start = time.perf_counter()
        else:
            collections_ms.append((info["generation"], (time.perf_counter() - gc_start) * 1000))

    if os.getenv("P61_TRACE_GC"):
        gc.callbacks.append(observe_collection)

    @asynccontextmanager
    async def lifespan(application: Any) -> Any:
        async with original(application):
            if os.getenv("P61_TRACE_BASELINE"):
                from scripts.trace_phase6 import install

                application.state.phase6_trace_source = install(application.state.cache)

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
            "gc_ms": list(collections_ms),
            "cache": dict(cache.counters) if cache else {},
            "redis_cache": dict(cache.redis.counters) if cache else {},
            "redis_ledger": dict(app.state.redis.counters),
            "accounting": dict(app.state.limits.counters),
            "phase6_trace": getattr(app.state, "phase6_trace_source", []),
            "semantic_performance": cache.performance(raw=True)
            if cache and hasattr(cache, "performance")
            else {},
        }

    app.add_api_route("/_benchmark/drain", drain, methods=["POST"])

    async def mock_delay(milliseconds: float) -> None:
        for provider in app.state.gateway.providers.values():
            if hasattr(provider, "delay"):
                provider.delay = milliseconds / 1000

    app.add_api_route("/_benchmark/mock-delay", mock_delay, methods=["POST"])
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


async def load(
    client: Any,
    key: str,
    count: int,
    kind: str,
    concurrency: int = 20,
    prompts: list[tuple[str, str]] | None = None,
    expectations: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    from scripts.benchmark_phase4 import summary

    gate = asyncio.Semaphore(concurrency)
    samples = []
    started = time.perf_counter()

    async def request(index: int) -> None:
        payload = {
            "model": "bench",
            "messages": [{"role": "user", "content": "hello world"}],
            "temperature": 0.1,
            "max_tokens": 100,
        }
        if prompts is not None:
            context, prompt = prompts[index]
            payload["messages"] = [
                {"role": "system", "content": context},
                {"role": "user", "content": prompt},
            ]
        elif kind == "miss":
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
            if expectations is not None:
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
            if response.status_code != 200:
                try:
                    samples[-1]["error_code"] = response.json().get("error", {}).get("code")
                except ValueError:
                    samples[-1]["error_code"] = "non_json_error"
            if expectations is not None:
                category, expected = expectations[index]
                samples[-1]["prompt_type"] = category
                samples[-1]["expected_source_text"] = expected
                samples[-1]["false_hit"] = (
                    response.headers.get("X-Gateway-Cache") in ("hit-exact", "hit-semantic")
                    and response.json()["choices"][0]["message"]["content"]
                    != "Mock response: " + expected
                )

    await asyncio.gather(*(request(i) for i in range(count)))
    elapsed = time.perf_counter() - started
    return {
        "samples": samples,
        "elapsed_seconds": elapsed,
        **summary([s["latency_ms"] for s in samples], elapsed),
    }


def mixed_prompts() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    from scripts.benchmark_cache_quality import PARAPHRASES

    nonce = uuid4().hex
    exact = [(f"{nonce} exact {i}", f"How do I see order {i}?") for i in range(20)]
    seeds = list(exact)
    queries = exact * 5
    for i in range(50):
        stored, query = PARAPHRASES[i % len(PARAPHRASES)]
        context = f"{nonce} paraphrase {i}"
        seeds.append((context, stored))
        queries.append((context, query))
        queries.append((f"{nonce} unique {i}", f"Explain the billing period for item {i}."))
    random.Random(61).shuffle(queries)
    return seeds, queries


def heldout_mixed_prompts() -> tuple[
    list[tuple[str, str]], list[tuple[str, str]], list[tuple[str, str]]
]:
    if not (ROOT / "eval/reports/test-final.json").exists():
        raise RuntimeError(
            "Freeze and evaluate the held-out selection once before mixed benchmarks"
        )
    rows = [
        json.loads(line) for line in (ROOT / "eval/semantic_pairs.jsonl").read_text().splitlines()
    ]
    positives = [row for row in rows if row["split"] == "test" and row["should_hit"]]
    nonce = uuid4().hex
    exact = [(f"{nonce} exact {i}", f"How do I see order {i}?") for i in range(10)]
    seeds = list(exact)
    labeled = [(context, prompt, "exact_repeat", prompt) for context, prompt in exact * 4]
    for index, row in enumerate(positives[:20]):
        context = f"{nonce} paraphrase {index}"
        seeds.append((context, row["text_a"]))
        labeled.append((context, row["text_b"], "paraphrase", row["text_a"]))
        unique = f"Explain billing item {nonce} {index}."
        labeled.append((f"{nonce} unique {index}", unique, "unique", unique))
    random.Random(7).shuffle(labeled)
    return (
        seeds,
        [(c, p) for c, p, _, _ in labeled],
        [(kind, expected) for _, _, kind, expected in labeled],
    )


async def main(args: argparse.Namespace) -> None:
    from pydantic import SecretStr
    from sqlalchemy import func, select, text

    import scripts.benchmark_phase51 as worker
    from app.core.config import Settings
    from app.db.models import Base, RequestLog, Tenant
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
        "qualification_status": "unqualified until startup and client-error checks pass",
        "trials": [],
        "notes": [
            "Request counts: probes1000, paired200, Phase7 mixed80; paired t interval df4",
            f"HTTP embedder: {args.embedder}; model performance separately",
            "Redis command25ms; overall lookup150ms; per-stage ceilings from selected revision",
            (
                "Phase7 mixed uses frozen held-out paraphrases and source-entry attribution; "
                "mock responses do not establish real answer correctness"
                if args.phase7_mixed
                else "Semantic hits use whitespace variants with identical tokenization; "
                "not a quality test"
            ),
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

        async def run(
            source: Path, mode: str, kind: str, delay: int, concurrency: int = 20
        ) -> dict[str, Any]:
            async with db.sessions.begin() as session:
                tenant = await session.get(Tenant, key.tenant_id)
                assert tenant is not None
                tenant.cache_mode = mode
            config.mock_latency_ms = delay
            if args.phase61 or args.phase7_mixed:
                config.cache_embedder = (
                    args.embedder if mode in ("semantic", "semantic_shadow") else "fake"
                )
            values = config.model_dump(mode="json", exclude_none=True)
            if args.probe and source != ROOT:
                # Preserve the reference revision's own stage defaults.
                for setting in ("cache_semantic_max_wait_ms", "cache_semantic_vector_timeout_ms"):
                    values.pop(setting, None)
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
                prompts = None
                expectations = None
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
                if kind == "mixed":
                    if args.phase7_mixed:
                        seeds, prompts, expectations = heldout_mixed_prompts()
                    else:
                        seeds, prompts = mixed_prompts()
                    if mode != "off":
                        await client.post("/_benchmark/mock-delay", params={"milliseconds": 0})
                        for seed in seeds:
                            await load(client, key.key, 1, "seed", 1, [seed])
                            await client.post("/_benchmark/drain")
                        await client.post("/_benchmark/mock-delay", params={"milliseconds": delay})
                before = (await client.post("/_benchmark/drain")).json()
                if mode == "semantic" and before["cache"].get("embedder_startup_errors"):
                    raise RuntimeError(
                        "Real embedder failed startup; refusing invalid qualification"
                    )
                count = args.probe_count if args.probe else (80 if args.phase7_mixed else 200)
                result = await load(
                    client, key.key, count, kind, concurrency, prompts, expectations
                )
                after = (await client.post("/_benchmark/drain")).json()
                wanted = {s["id"] for s in result["samples"]}
                rows = [r for r in after["metrics"]["recent_requests"] if r["request_id"] in wanted]
                result.update(
                    {
                        "before": before,
                        "after": after,
                        "cpu_ms_per_request": (after["cpu_seconds"] - before["cpu_seconds"])
                        * 1000
                        / count,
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
                if kind == "mixed":
                    request_ids = [UUID(value) for value in wanted if value is not None]
                    async with db.sessions() as session:
                        cost = await session.scalar(
                            select(func.coalesce(func.sum(RequestLog.saved_cost), 0)).where(
                                RequestLog.id.in_(request_ids)
                            )
                        )
                        result["saved_cost"] = str(cost)
                        projected = await session.scalar(
                            select(func.coalesce(func.sum(RequestLog.shadow_saved_cost), 0)).where(
                                RequestLog.id.in_(request_ids)
                            )
                        )
                        result["shadow_estimated_saved_cost"] = str(projected)
                        shadow = (
                            await session.execute(
                                select(RequestLog.shadow_outcome, func.count())
                                .where(
                                    RequestLog.id.in_(request_ids),
                                    RequestLog.shadow_outcome.is_not(None),
                                )
                                .group_by(RequestLog.shadow_outcome)
                            )
                        ).all()
                        result["shadow_outcomes"] = {str(row[0]): row[1] for row in shadow}
                    if expectations is not None:
                        result["false_hits"] = sum(
                            sample["false_hit"] for sample in result["samples"]
                        )
                        result["hits_by_type"] = {
                            category: {
                                "requests": sum(
                                    s["prompt_type"] == category for s in result["samples"]
                                ),
                                "exact": sum(
                                    s["prompt_type"] == category and s["cache"] == "hit-exact"
                                    for s in result["samples"]
                                ),
                                "semantic": sum(
                                    s["prompt_type"] == category and s["cache"] == "hit-semantic"
                                    for s in result["samples"]
                                ),
                            }
                            for category in ("exact_repeat", "paraphrase", "unique")
                        }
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
                raw["probe"] = await run(
                    args.source.resolve(), "semantic", "miss", 0, args.concurrency
                )
                return
            if args.phase7_mixed:
                raw["mixed"] = []
                for delay in (500, 1500):
                    for concurrency in (5, 20):
                        for mode in ("off", "exact", "semantic", "semantic_shadow"):
                            result = await run(ROOT, mode, "mixed", delay, concurrency)
                            raw["mixed"].append(
                                {
                                    "delay_ms": delay,
                                    "concurrency": concurrency,
                                    "mode": mode,
                                    **result,
                                }
                            )
                            args.output.write_text(json.dumps(raw, indent=2))
                            print("mixed", delay, concurrency, mode, result["mean_ms"], flush=True)
                return
            if args.phase61:
                for case, concurrency, mode in (
                    ("miss-c5", 5, "semantic"),
                    ("miss-c20", 20, "semantic"),
                    ("disabled", 20, "off"),
                    ("disabled-p61", 20, "off"),
                    ("exact", 20, "exact"),
                ):
                    if args.case and case not in args.case:
                        continue
                    if case in ("exact", "disabled-p61") and args.exact_baseline is None:
                        continue
                    baseline = (
                        args.exact_baseline.resolve()
                        if case in ("exact", "disabled-p61")
                        else args.baseline
                    )
                    for pair in range(5):
                        phases = (
                            ("baseline", "current") if pair % 2 == 0 else ("current", "baseline")
                        )
                        for phase in phases:
                            result = await run(
                                baseline if phase == "baseline" else ROOT,
                                "off" if phase == "baseline" and case != "exact" else mode,
                                "exact" if case == "exact" else "miss",
                                0,
                                concurrency,
                            )
                            raw["trials"].append(
                                {"case": case, "pair": pair, "phase": phase, **result}
                            )
                            args.output.write_text(json.dumps(raw, indent=2))
                            print(case, pair, phase, round(result["mean_ms"], 3), flush=True)
                raw["paired"] = {}
                for case in dict.fromkeys(t["case"] for t in raw["trials"]):
                    baseline_trials = [
                        t for t in raw["trials"] if t["case"] == case and t["phase"] == "baseline"
                    ]
                    current_trials = [
                        t for t in raw["trials"] if t["case"] == case and t["phase"] == "current"
                    ]
                    differences = [
                        b["mean_ms"] - a["mean_ms"]
                        for a, b in zip(baseline_trials, current_trials, strict=True)
                    ]
                    mean = statistics.mean(differences)
                    margin = 2.776 * statistics.stdev(differences) / 5**0.5
                    raw["paired"][case] = {
                        "mean_ms": mean,
                        "interval95_ms": [mean - margin, mean + margin],
                        "differences_ms": differences,
                    }
                raw["mixed"] = []
                if args.case and "mixed" not in args.case:
                    return
                for delay in (500, 1500):
                    for mode in ("off", "exact", "semantic"):
                        result = await run(ROOT, mode, "mixed", delay)
                        raw["mixed"].append({"delay_ms": delay, "mode": mode, **result})
                        args.output.write_text(json.dumps(raw, indent=2))
                        print("mixed", delay, mode, round(result["mean_ms"], 3), flush=True)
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
    parser.add_argument("--probe-count", type=int, default=1000)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--phase61", action="store_true")
    parser.add_argument("--phase7-mixed", action="store_true")
    parser.add_argument(
        "--case",
        action="append",
        choices=["miss-c5", "miss-c20", "disabled", "disabled-p61", "exact", "mixed"],
    )
    parser.add_argument("--exact-baseline", type=Path)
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
