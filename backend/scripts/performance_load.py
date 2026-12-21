"""Run k6 against a disposable mock-backed gateway and capture resource time series."""

import argparse
import asyncio
import gzip
import json
import os
import re
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from fastapi import FastAPI
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.main import create_app
from app.services.limits import period_bounds
from scripts.performance import (
    CLOCK_DRIFT_LIMIT,
    ERROR_LIMIT,
    P95_LIMIT_MS,
    REPORTS,
    SEED,
    evidence,
    trace,
    write_json,
)
from scripts.performance_http import (
    ADMISSION_REDIS,
    CACHE_REDIS,
    CONTAINER,
    MODES,
    Upstream,
    benchmark_configuration,
    records,
    serve,
    setup,
    window,
)

SAMPLE_INTERVAL = 5.0
MAX_SAMPLE_GAP = 2 * SAMPLE_INTERVAL


def duration_seconds(value: str) -> float:
    match = re.fullmatch(r"([1-9][0-9]*)([smh])", value)
    if not match:
        raise ValueError("Use a positive whole number followed by s, m or h.")
    return int(match[1]) * {"s": 1.0, "m": 60.0, "h": 3600.0}[match[2]]


def continuity(
    samples: list[dict[str, Any]], expected: float, elapsed: float, wall_elapsed: float
) -> dict[str, Any]:
    times = [0.0, *(sample["seconds"] for sample in samples), elapsed]
    gap = max(right - left for left, right in zip(times, times[1:], strict=False))
    drift = max(
        abs(wall_elapsed - elapsed),
        *(abs(sample["wall_elapsed_seconds"] - sample["seconds"]) for sample in samples),
        0.0,
    )
    complete_samples = sum(
        sample.get("process_rss_kib") is not None
        and sample.get("file_descriptors") is not None
        and "postgres_connections" in sample
        and "active_budget_reservations" in sample
        and all(
            "connected_clients" in sample.get(name, {})
            for name in ("admission_redis", "cache_redis")
        )
        for sample in samples
    )
    coverage = complete_samples / max(1, int(expected / SAMPLE_INTERVAL))
    return {
        "expected_seconds": expected,
        "monotonic_seconds": elapsed,
        "wall_seconds": wall_elapsed,
        "max_sample_gap_seconds": gap,
        "max_clock_drift_seconds": drift,
        "complete_samples": complete_samples,
        "sample_coverage": min(1.0, coverage),
        "valid": expected <= elapsed <= expected + MAX_SAMPLE_GAP
        and gap <= MAX_SAMPLE_GAP
        and drift <= CLOCK_DRIFT_LIMIT
        and coverage >= 0.95,
    }


def read_values(path: str) -> dict[str, str]:
    source = Path(path)
    if not source.exists():
        return {}
    return dict(
        line.replace(":", "", 1).split(maxsplit=1)
        for line in source.read_text().splitlines()
        if len(line.split()) >= 2
    )


def process_stats() -> dict[str, Any]:
    status = read_values("/proc/self/status")
    fds = Path("/proc/self/fd")
    memory = Path("/sys/fs/cgroup/memory.current")
    limits = Path("/sys/fs/cgroup/memory.max")
    return {
        "process_cpu_seconds": time.process_time(),
        "process_rss_kib": int(status["VmRSS"].split()[0]) if "VmRSS" in status else None,
        "file_descriptors": len(list(fds.iterdir())) if fds.is_dir() else None,
        "container_memory_bytes": int(memory.read_text()) if memory.exists() else None,
        "container_memory_limit": limits.read_text().strip() if limits.exists() else None,
        "container_cpu_stat": read_values("/sys/fs/cgroup/cpu.stat"),
        "container_memory_events": read_values("/sys/fs/cgroup/memory.events"),
    }


async def resource_sample(app: FastAPI, tenants: dict[str, UUID] | None = None) -> dict[str, Any]:
    data = await asyncio.to_thread(process_stats)
    pool = app.state.database.engine.pool
    data.update(
        {
            "async_tasks": len(asyncio.all_tasks()),
            "usage_queue": app.state.usage_logger.queue.qsize(),
            "usage_drops": app.state.usage_logger.dropped_records,
            "cache_writer_queue": app.state.cache.queue.qsize(),
            "cache_writer_drops": app.state.cache.counters["queue_drops"],
            "pending_reconciliations": len(app.state.limits.pending),
            "db_pool_checked_out": pool.checkedout(),
            "db_pool_size": pool.size(),
            "db_pool_overflow": pool.overflow(),
        }
    )
    query = "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
    try:
        async with asyncio.timeout(2), app.state.database.sessions() as session:
            data["postgres_connections"] = await session.scalar(text(query))
    except (TimeoutError, OSError, SQLAlchemyError) as exc:
        data["postgres_sample_error"] = type(exc).__name__
    for label, location in (("admission_redis", ADMISSION_REDIS), ("cache_redis", CACHE_REDIS)):
        try:
            async with asyncio.timeout(2), Redis.from_url(location) as redis:
                info = await redis.info()
                data[label] = {
                    key: info[key]
                    for key in (
                        "connected_clients",
                        "used_memory",
                        "used_cpu_sys",
                        "used_cpu_user",
                        "total_commands_processed",
                    )
                }
                if label == "admission_redis" and tenants is not None:
                    period, _ = period_bounds(datetime.now(UTC))
                    counts = [
                        int(
                            await redis.execute_command(
                                "HLEN", app.state.limits.budget_keys(tenant, period)[1]
                            )
                        )
                        for tenant in tenants.values()
                    ]
                    data["active_budget_reservations"] = sum(counts)
        except (TimeoutError, OSError, RedisError) as exc:
            data[label] = {"sample_error": type(exc).__name__}
    return data


def metric(summary: dict[str, Any], key: str, field: str, default: float = 0) -> float:
    series = summary.get("metrics", {}).get(key, {})
    values = series.get("values", series)
    if field == "rate" and "value" in values:
        return float(values["value"])
    return float(values.get(field, default))


async def k6(
    args: argparse.Namespace,
    app: FastAPI,
    base: str,
    keys: dict[str, dict[str, str]],
    tenants: dict[str, UUID],
    output: Path,
    series: list[dict[str, Any]],
) -> dict[str, Any]:
    executable = shutil.which("k6")
    if executable is None:
        raise RuntimeError("k6 executable is required")
    output.parent.mkdir(parents=True, exist_ok=True)
    journal = output.with_suffix(".resources.jsonl")
    raw = output.with_suffix(".partial.events.json")
    summary = output.with_suffix(".partial.k6-summary.json")
    packed = output.with_suffix(".events.json.gz")
    if any(path.exists() for path in (output, journal, raw, summary, packed)):
        raise FileExistsError(f"Choose a fresh evidence path: {output}")
    with journal.open("x", encoding="utf-8", buffering=1) as stream:
        env = dict(
            os.environ,
            PERF_URL=base,
            PERF_KEY_A=keys["a"]["Authorization"].removeprefix("Bearer "),
            PERF_KEY_B=keys["b"]["Authorization"].removeprefix("Bearer "),
            PERF_PROFILE=args.profile,
            PERF_MODE=args.mode,
            PERF_STAGE_TIMING="1" if args.stage_timing else "0",
            PERF_DURATION=args.duration,
            PERF_RATE=str(args.rate),
            PERF_MAX_VUS=str(args.max_vus),
            K6_NO_USAGE_REPORT="true",
            K6_NO_THRESHOLDS="false",
        )
        process = await asyncio.create_subprocess_exec(
            executable,
            "run",
            "--quiet",
            "--summary-export",
            str(summary),
            "--out",
            f"json={raw}",
            str(Path(__file__).with_name("performance_k6.js")),
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
        )
        started = time.monotonic()
        started_utc = datetime.now(UTC)
        tick = started
        wait_task = asyncio.create_task(process.wait())
        clock_abort = False
        try:
            while not wait_task.done():
                stamp = time.monotonic()
                stamp_utc = datetime.now(UTC)
                sample = await resource_sample(app, tenants)
                sample["seconds"] = stamp - started
                sample["utc"] = stamp_utc.isoformat()
                sample["wall_elapsed_seconds"] = (stamp_utc - started_utc).total_seconds()
                sample["scheduler_delay_seconds"] = max(0.0, stamp - tick)
                series.append(sample)
                stream.write(json.dumps(sample) + "\n")
                if args.profile in {"arrival", "soak"} and (
                    abs(sample["wall_elapsed_seconds"] - sample["seconds"]) > CLOCK_DRIFT_LIMIT
                ):
                    clock_abort = True
                    break
                tick += SAMPLE_INTERVAL
                while tick <= time.monotonic():
                    tick += SAMPLE_INTERVAL
                await asyncio.wait({wait_task}, timeout=tick - time.monotonic())
        finally:
            if process.returncode is None:
                try:
                    process.terminate()
                except ProcessLookupError:
                    pass
                _, pending = await asyncio.wait({wait_task}, timeout=5)
                if pending:
                    process.kill()
                    await wait_task
        result_code = await wait_task
        elapsed = time.monotonic() - started
        ended_utc = datetime.now(UTC)
        if raw.exists():
            with raw.open("rb") as source, gzip.open(packed, "wb") as destination:
                shutil.copyfileobj(source, destination)
            raw.unlink()
        result = json.loads(summary.read_bytes()) if summary.exists() else {}
        if summary.exists():
            summary.unlink()
        total = metric(result, "benchmark_requests", "count")
        return {
            "exit_code": result_code,
            "elapsed_seconds": elapsed,
            "started_utc": started_utc.isoformat(),
            "ended_utc": ended_utc.isoformat(),
            "resource_journal": journal.name,
            "stopped_for_clock_discontinuity": clock_abort,
            "continuity": continuity(
                series,
                duration_seconds(args.duration),
                elapsed,
                (ended_utc - started_utc).total_seconds(),
            )
            if args.profile in {"arrival", "soak"}
            else None,
            "requested_arrival_rps": args.rate
            if args.profile in {"arrival", "stress", "spike", "soak"}
            else None,
            "achieved_rps": metric(result, "benchmark_requests", "rate"),
            "requests": int(total),
            "successes": int(metric(result, "benchmark_success", "count")),
            "policy_rejections": int(metric(result, "benchmark_policy_rejections", "count")),
            "unexpected_error_rate": metric(result, "benchmark_unexpected_failures", "rate"),
            "p95_ms": metric(result, "benchmark_success_latency_ms", "p(95)") if total else None,
            "p99_ms": metric(result, "benchmark_success_latency_ms", "p(99)") if total else None,
            "dropped_iterations": int(metric(result, "dropped_iterations", "count")),
            "max_active_vus": int(metric(result, "vus", "max")),
            "k6_summary": result,
            "raw_events": packed.name if packed.exists() else None,
        }


async def run(args: argparse.Namespace, output: Path) -> None:
    mode = MODES[args.mode]
    partial = output.with_suffix(".partial.run.json")
    if await asyncio.to_thread(output.exists) or await asyncio.to_thread(partial.exists):
        raise FileExistsError(f"Choose a fresh evidence path: {output}")
    report = evidence(
        "k6-" + args.profile,
        "B" if CONTAINER else "A",
        {
            "seed": SEED,
            "duration": args.duration,
            "target_rate": args.rate,
            "max_vus": args.max_vus,
            "mock_latency_ms": 50,
            "gateway_workers": 1,
            "gateway_instances": 1,
            "warmup_requests": 10,
            "mode": args.mode,
            "collect_stage_timing": args.stage_timing,
            "mock_rejection_percent": mode.reject_percent,
            "fixed_tier": "powerful" if args.mode == "basic" else "SSE and structured only",
            "stream_transport": "k6 buffered SSE, completion only",
        },
    )
    report["phase_utc"] = {"startup": datetime.now(UTC).isoformat()}
    if CONTAINER:
        report.update(
            commit=os.environ["PERFORMANCE_COMMIT"],
            tracked_tree_clean=os.environ.get("PERFORMANCE_TREE_CLEAN") == "1",
        )
        report["environment"]["host_preflight"] = "environment.json"
    series: list[dict[str, Any]] = []
    with benchmark_configuration() as config:
        mock = Upstream(50, reject_percent=mode.reject_percent, rejection_tiers=("small",))
        async with serve(mock.app()) as mock_url:
            config.openai_base_url = mock_url + "/v1"
            gateway = create_app(config)
            async with (
                serve(gateway) as url,
                httpx.AsyncClient(base_url=url, trust_env=False) as client,
            ):
                (await client.get("/readyz")).raise_for_status()
                await asyncio.sleep(1)
                report["phase_utc"]["warmup"] = datetime.now(UTC).isoformat()
                _, warm_keys = await setup(gateway, client, MODES["basic"], ("a", "b"))
                warm, warmup_seconds = await window(
                    client,
                    trace(SEED, "exact-0", 10),
                    warm_keys,
                    "powerful",
                    2,
                    None,
                )
                tenants, keys = await setup(gateway, client, mode, ("a", "b"))
                await gateway.state.usage_logger.flush()
                upstream_before = mock.calls
                drops_before = gateway.state.usage_logger.dropped_records
                limits_before = gateway.state.limits.counters.copy()
                redis_before = gateway.state.limits.redis.counters.copy()
                report["phase_utc"]["measurement"] = datetime.now(UTC).isoformat()
                write_json(partial, report)
                result = await k6(args, gateway, url, keys, tenants, output, series)
                result["upstream_calls"] = mock.calls - upstream_before
                report["phase_utc"]["cleanup"] = datetime.now(UTC).isoformat()
                write_json(partial, {**report, "measurement": result, "resource_series": series})
                accounting = await records(gateway, tenants)
                result["usage_drops"] = gateway.state.usage_logger.dropped_records - drops_before
                result["admission_counters"] = dict(gateway.state.limits.counters - limits_before)
                result["redis_runtime_counters"] = dict(
                    gateway.state.limits.redis.counters - redis_before
                )
                series.append(
                    {
                        "seconds": result["elapsed_seconds"],
                        "after_flush": True,
                        **await resource_sample(gateway, tenants),
                    }
                )
                if accounting["active_reservations_after_flush"]:
                    await asyncio.sleep(15)
                    later = await records(gateway, tenants)
                    result["settlement_followup"] = {
                        "delay_seconds": 15,
                        "active_reservations": later["active_reservations_after_flush"],
                        "pending_reconciliations": len(gateway.state.limits.pending),
                        "admission_counters": dict(gateway.state.limits.counters - limits_before),
                    }
                report.update(
                    measurement=result,
                    accounting=accounting,
                    resource_series=series,
                    warmup_failures=[row for row in warm if not row["valid_response"]],
                    warmup_seconds=warmup_seconds,
                    threshold_results={
                        "unexpected_error_rate_below_1_percent": result["unexpected_error_rate"]
                        < ERROR_LIMIT,
                        "p95_at_most_250_ms": result["p95_ms"] is not None
                        and 0 < result["p95_ms"] <= P95_LIMIT_MS,
                        "no_dropped_iterations": result["dropped_iterations"] == 0,
                        "no_dropped_usage": result["usage_drops"] == 0,
                        "no_active_reservations_after_flush": accounting[
                            "active_reservations_after_flush"
                        ]
                        == 0,
                        "arrival_continuity": result["continuity"]["valid"]
                        if result["continuity"] is not None
                        else None,
                        "offered_rate_within_1_percent": result["achieved_rps"] >= 0.99 * args.rate
                        if args.profile in {"arrival", "soak"}
                        else None,
                    },
                )
    report["phase_utc"]["finished"] = datetime.now(UTC).isoformat()
    write_json(output, report)
    partial.unlink()
    if not report["measurement"]["requests"] or report["measurement"]["exit_code"] != 0:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "profile", choices=("smoke", "baseline", "arrival", "ramp", "stress", "spike", "soak")
    )
    parser.add_argument("--rate", type=int, choices=range(1, 101), default=30, metavar="RATE")
    parser.add_argument("--mode", choices=("basic", "supported"), default="basic")
    parser.add_argument("--stage-timing", action="store_true")
    parser.add_argument("--duration", default="30s")
    parser.add_argument("--max-vus", type=int, choices=range(5, 201), default=100, metavar="N")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        duration_seconds(args.duration)
    except ValueError as exc:
        parser.error(str(exc))
    asyncio.run(run(args, args.output or REPORTS / "raw" / "load" / f"{args.profile}.json"))


if __name__ == "__main__":
    main()
