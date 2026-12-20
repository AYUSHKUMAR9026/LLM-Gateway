"""Run k6 against a disposable mock-backed gateway and capture resource time series."""

import argparse
import asyncio
import gzip
import json
import os
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import httpx
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text

from app.main import create_app
from scripts.performance import (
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


async def resource_sample(app: FastAPI) -> dict[str, Any]:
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
    except (TimeoutError, OSError) as exc:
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
        except (TimeoutError, OSError) as exc:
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
    output: Path,
    series: list[dict[str, Any]],
) -> dict[str, Any]:
    executable = shutil.which("k6")
    if executable is None:
        raise RuntimeError("k6 executable is required")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="gateway-k6-") as folder:
        summary = Path(folder) / "summary.json"
        raw = Path(folder) / "events.json"
        env = dict(
            os.environ,
            PERF_URL=base,
            PERF_KEY_A=keys["a"]["Authorization"].removeprefix("Bearer "),
            PERF_KEY_B=keys["b"]["Authorization"].removeprefix("Bearer "),
            PERF_PROFILE=args.profile,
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
        wait_task = asyncio.create_task(process.wait())
        try:
            while not wait_task.done():
                sample = await resource_sample(app)
                sample["seconds"] = time.monotonic() - started
                series.append(sample)
                await asyncio.wait({wait_task}, timeout=5)
            result_code = await wait_task
        finally:
            if process.returncode is None:
                process.terminate()
                await process.wait()
        packed = output.with_suffix(".events.json.gz")
        if raw.exists():
            with raw.open("rb") as source, gzip.open(packed, "wb") as destination:
                shutil.copyfileobj(source, destination)
        result = json.loads(summary.read_bytes()) if summary.exists() else {}
        total = metric(result, "benchmark_requests", "count")
        return {
            "exit_code": result_code,
            "elapsed_seconds": time.monotonic() - started,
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
            "fixed_tier": "powerful",
            "stream_transport": "k6 buffered SSE, completion only",
        },
    )
    if CONTAINER:
        report.update(
            commit=os.environ["PERFORMANCE_COMMIT"],
            tracked_tree_clean=os.environ.get("PERFORMANCE_TREE_CLEAN") == "1",
        )
        report["environment"]["host_preflight"] = "environment.json"
    series: list[dict[str, Any]] = []
    with benchmark_configuration() as config:
        mock = Upstream(50)
        async with serve(mock.app()) as mock_url:
            config.openai_base_url = mock_url + "/v1"
            gateway = create_app(config)
            async with (
                serve(gateway) as url,
                httpx.AsyncClient(base_url=url, trust_env=False) as client,
            ):
                (await client.get("/readyz")).raise_for_status()
                await asyncio.sleep(1)
                _, warm_keys = await setup(gateway, client, MODES["basic"], ("a", "b"))
                warm, warmup_seconds = await window(
                    client,
                    trace(SEED, "exact-0", 10),
                    warm_keys,
                    "powerful",
                    2,
                    None,
                )
                tenants, keys = await setup(gateway, client, MODES["basic"], ("a", "b"))
                await gateway.state.usage_logger.flush()
                upstream_before = mock.calls
                drops_before = gateway.state.usage_logger.dropped_records
                limits_before = gateway.state.limits.counters.copy()
                result = await k6(args, gateway, url, keys, output, series)
                result["upstream_calls"] = mock.calls - upstream_before
                accounting = await records(gateway, tenants)
                result["usage_drops"] = gateway.state.usage_logger.dropped_records - drops_before
                result["admission_counters"] = dict(gateway.state.limits.counters - limits_before)
                series.append(
                    {
                        "seconds": result["elapsed_seconds"],
                        "after_flush": True,
                        **await resource_sample(gateway),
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
                    },
                )
    write_json(output, report)
    if not report["measurement"]["requests"] or report["measurement"]["exit_code"] != 0:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "profile", choices=("smoke", "baseline", "arrival", "ramp", "stress", "spike", "soak")
    )
    parser.add_argument("--rate", type=int, choices=range(1, 101), default=30, metavar="RATE")
    parser.add_argument("--duration", default="30s")
    parser.add_argument("--max-vus", type=int, choices=range(5, 201), default=100, metavar="N")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    asyncio.run(run(args, args.output or REPORTS / "raw" / "load" / f"{args.profile}.json"))


if __name__ == "__main__":
    main()
