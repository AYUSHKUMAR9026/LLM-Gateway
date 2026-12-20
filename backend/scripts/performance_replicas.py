"""Topology C mock-only replica scaling and replica-stop recovery probes."""

import argparse
import asyncio
import os
import signal
import sys
import time
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from itertools import cycle
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse
from redis.asyncio import Redis
from sqlalchemy import func, select

from app.db.models import RequestLog
from app.db.session import Database
from app.main import create_app
from scripts.performance import REPORTS, SEED, evidence, trace, write_json
from scripts.performance_http import (
    ADMISSION_REDIS,
    CONTAINER,
    MODES,
    Upstream,
    benchmark_configuration,
    serve,
    setup,
    summary,
    window,
)
from scripts.performance_load import read_values


async def worker(args: argparse.Namespace) -> None:
    affinity = {int(cpu) for cpu in args.cpus.split(",") if cpu}
    if affinity:
        os.sched_setaffinity(0, affinity)  # type: ignore[attr-defined, unused-ignore]
    from pydantic import SecretStr

    with benchmark_configuration() as config:
        config.openai_base_url = os.environ["PERF_REPLICA_UPSTREAM"] + "/v1"
        config.redis_prefix = os.environ["PERF_REPLICA_PREFIX"]
        config.cache_redis_prefix = config.redis_prefix
        config.admin_token = SecretStr(os.environ["PERF_REPLICA_ADMIN"])
        config.key_hash_secret = SecretStr(os.environ["PERF_REPLICA_HASH"])
        stop = asyncio.Event()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
        async with serve(create_app(config)) as address:
            await asyncio.to_thread(Path(args.ready).write_text, address, encoding="ascii")
            await stop.wait()


@asynccontextmanager
async def replica(
    folder: Path,
    index: int,
    cpus: set[int],
    env: dict[str, str],
) -> AsyncIterator[tuple[asyncio.subprocess.Process, str]]:
    ready = folder / f"worker-{index}.ready"
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "scripts.performance_replicas",
        "worker",
        "--ready",
        str(ready),
        "--cpus",
        ",".join(str(cpu) for cpu in sorted(cpus)),
        env=env,
    )
    try:
        async with asyncio.timeout(30):
            while not ready.exists():
                if process.returncode is not None:
                    raise RuntimeError(f"Replica failed to start, status {process.returncode}")
                await asyncio.sleep(0.05)
        yield process, ready.read_text(encoding="ascii")
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 15)
            except TimeoutError:
                process.kill()
                await process.wait()


def proxy(backends: list[str], client: httpx.AsyncClient, distribution: Counter[str]) -> FastAPI:
    app = FastAPI()
    schedule = cycle(backends)

    @app.post("/v1/chat/completions")
    async def forward(request: Request) -> Response:
        target = next(schedule)
        distribution[target] += 1
        outgoing = client.build_request(
            "POST",
            target + "/v1/chat/completions",
            content=await request.body(),
            headers={
                name: request.headers[name]
                for name in ("authorization", "content-type")
                if name in request.headers
            },
        )
        try:
            response = await client.send(outgoing, stream=True)
        except httpx.TransportError:
            return Response(
                '{"error":{"code":"replica_unavailable"}}',
                status_code=503,
                media_type="application/json",
            )
        headers = {
            key: response.headers[key]
            for key in (
                "content-type",
                "x-gateway-request-id",
                "server-timing",
            )
            if key in response.headers
        }

        async def stream() -> AsyncIterator[bytes]:
            try:
                async for chunk in response.aiter_raw():
                    yield chunk
            finally:
                await response.aclose()

        return StreamingResponse(stream(), status_code=response.status_code, headers=headers)

    return app


def workers_sample(
    workers: list[tuple[asyncio.subprocess.Process, str]],
) -> list[dict[str, int | None]]:
    result = []
    for process, _ in workers:
        root = Path(f"/proc/{process.pid}")
        status = read_values(str(root / "status"))
        stat = (root / "stat").read_text().rsplit(")", 1)[-1].split() if status else []
        result.append(
            {
                "pid": process.pid,
                "rss_kib": int(status["VmRSS"].split()[0]) if "VmRSS" in status else None,
                "cpu_ticks": int(stat[11]) + int(stat[12]) if stat else None,
                "fds": len(list((root / "fd").iterdir())) if status else None,
            }
        )
    return result


async def run_case(
    count: int,
    cpus: list[set[int]],
    requests: int,
    concurrency: int,
    fault: bool,
) -> dict[str, Any]:
    mock = Upstream(50)
    with benchmark_configuration() as config, TemporaryDirectory(prefix="perf-replicas-") as tmp:
        async with AsyncExitStack() as stack:
            upstream = await stack.enter_async_context(serve(mock.app()))
            env = dict(
                os.environ,
                PERF_REPLICA_UPSTREAM=upstream,
                PERF_REPLICA_PREFIX=config.redis_prefix,
                PERF_REPLICA_ADMIN=config.admin_token.get_secret_value(),
                PERF_REPLICA_HASH=config.key_hash_secret.get_secret_value(),
            )
            workers = [
                await stack.enter_async_context(replica(Path(tmp), i, cpus[i], env))
                for i in range(count)
            ]
            addresses = [address for _, address in workers]
            database = Database(config)
            stack.push_async_callback(database.close)
            local = FastAPI()
            local.state.settings = config
            local.state.database = database
            async with httpx.AsyncClient(base_url=addresses[0], trust_env=False) as admin:
                (await admin.get("/readyz")).raise_for_status()
                tenants, headers = await setup(local, admin, MODES["basic"], ("a", "b"))
            transport = await stack.enter_async_context(
                httpx.AsyncClient(trust_env=False, timeout=10)
            )
            trials = []
            for phase, backends in (
                (
                    ("before", addresses),
                    ("replica_stopped", addresses),
                    ("removed_from_rotation", addresses[:1]),
                )
                if fault
                else (("normal", addresses),)
            ):
                if phase == "replica_stopped":
                    stopped = time.monotonic()
                    workers[-1][0].terminate()
                    await workers[-1][0].wait()
                distribution: Counter[str] = Counter()
                url = await stack.enter_async_context(
                    serve(proxy(backends, transport, distribution))
                )
                async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=10) as client:
                    if phase in {"normal", "before"}:
                        await window(
                            client, trace(SEED + 1, "exact-0", 10), headers, "powerful", 2, None
                        )
                        distribution.clear()
                    before = workers_sample(workers)
                    calls_before = mock.calls
                    samples, seconds = await window(
                        client,
                        trace(SEED, "exact-0", requests),
                        headers,
                        "powerful",
                        concurrency,
                        None,
                    )
                    after = workers_sample(workers)
                trials.append(
                    {
                        "phase": phase,
                        **summary(samples, seconds),
                        "samples": samples,
                        "provider_calls": mock.calls - calls_before,
                        "distribution": dict(distribution),
                        "workers_before": before,
                        "workers_after": after,
                    }
                )
                if phase == "removed_from_rotation":
                    trials[-1]["seconds_since_stop_started"] = time.monotonic() - stopped
            await asyncio.sleep(0.5)
            async with database.sessions() as db:
                count_rows, cost = (
                    await db.execute(
                        select(func.count(), func.sum(RequestLog.cost)).where(
                            RequestLog.tenant_id.in_(tenants.values()),
                        )
                    )
                ).one()
                database_ids = {
                    str(row)
                    for row in await db.scalars(
                        select(RequestLog.id).where(
                            RequestLog.tenant_id.in_(tenants.values()),
                        )
                    )
                }
            successful_ids = [
                row["id"] for trial in trials for row in trial["samples"] if row["valid_response"]
            ]
            reservations: dict[str, int] = {}
            async with Redis.from_url(ADMISSION_REDIS) as redis:
                for identity in tenants.values():
                    prefix = f"{config.redis_prefix}:{{{identity}}}"
                    reservations[str(identity)] = sum(
                        [
                            int(await redis.execute_command("HLEN", key))
                            async for key in redis.scan_iter(
                                match=prefix + ":budget:*:reservations"
                            )
                        ]
                    )
            return {
                "instances": count,
                "concurrency": concurrency,
                "cpus": [sorted(mask) for mask in cpus],
                "trials": trials,
                "accounting": {
                    "persisted_rows_including_warmup": count_rows,
                    "notional_cost": str(cost),
                    "duplicate_response_gateway_ids": len(successful_ids)
                    - len(set(successful_ids)),
                    "successful_ids_missing_from_database": sum(
                        identity not in database_ids for identity in successful_ids
                    ),
                    "active_budget_reservations": reservations,
                },
            }


async def run(args: argparse.Namespace) -> None:
    if not CONTAINER or not hasattr(os, "sched_getaffinity"):
        raise RuntimeError("Use the isolated Linux Compose benchmark environment for Topology C")
    allowed = sorted(os.sched_getaffinity(0))
    if len(allowed) < 2:
        raise RuntimeError("Scaling probe requires two CPUs")
    report = evidence(
        args.mode,
        "C",
        {
            "workers_per_instance": 1,
            "mock_latency_ms": 50,
            "load": "bounded closed-loop",
            "fixture": "fresh synthetic tenants sharing PostgreSQL and both Redis services",
            "seed": SEED,
            "cpu_allocation": "Linux per-process allowed CPU sets",
            "proxy": "local round robin with explicit removal of the stopped backend",
        },
    )
    report.update(commit=os.environ["PERFORMANCE_COMMIT"], cases=[])
    output = args.output or REPORTS / f"{args.mode}.json"
    if args.mode == "resilience-under-load":
        report["cases"].append(
            await run_case(2, [{allowed[0]}, {allowed[1]}], args.requests, args.concurrency, True)
        )
    else:
        for experiment, first in (
            ("increase_total_cpu", {allowed[0]}),
            ("fixed_total_cpu", set(allowed[:2])),
        ):
            one = await run_case(1, [first], args.requests, args.concurrency, False)
            two = await run_case(
                2, [{allowed[0]}, {allowed[1]}], args.requests, args.concurrency, False
            )
            one_rps = one["trials"][0]["successful_rps"]
            two_rps = two["trials"][0]["successful_rps"]
            report["cases"].append(
                {
                    "experiment": experiment,
                    "one": one,
                    "two": two,
                    "closed_loop_scaling_efficiency": two_rps / (2 * one_rps) if one_rps else None,
                }
            )
            write_json(output, report)
    write_json(output, report)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("scalability", "resilience-under-load", "worker"))
    parser.add_argument("--ready")
    parser.add_argument("--cpus", default="")
    parser.add_argument("--requests", default=300, type=int, choices=range(10, 5001), metavar="N")
    parser.add_argument("--concurrency", default=20, type=int, choices=range(1, 51), metavar="N")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    asyncio.run(worker(args) if args.mode == "worker" else run(args))


if __name__ == "__main__":
    main()
