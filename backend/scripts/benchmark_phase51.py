"""Phase 5.1 paired HTTP trials at the default 25 ms timeout.

Run without other test/benchmark workloads. Uses an isolated database schema and key prefix.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import httpx
from redis.exceptions import RedisError

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]


def measurement_loop() -> asyncio.AbstractEventLoop:
    """Use Uvicorn's production loop on Linux, identically for both revisions."""
    if sys.platform != "win32":
        import uvloop

        return cast(asyncio.AbstractEventLoop, uvloop.new_event_loop())
    from scripts.benchmark_phase4 import MeasurementLoop

    return MeasurementLoop()


def serve(args: argparse.Namespace) -> None:
    sys.path.insert(0, str(args.source))
    import uvicorn

    from app.core.config import Settings
    from app.main import create_app

    config = Settings(**json.loads(args.config.read_text()))
    app = create_app(config)
    transport_batches: deque[dict[str, Any]] = deque(maxlen=2000)
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: Any) -> Any:
        async with original_lifespan(application):
            runtime = getattr(application.state, "redis", None)
            if runtime is not None and hasattr(runtime, "batcher"):
                batcher = runtime.batcher
                send = batcher._send

                def measured_send(commands: Any) -> Any:
                    started, cpu = time.perf_counter(), time.thread_time()
                    failure = ""
                    try:
                        return send(commands)
                    except Exception as error:
                        failure = type(error).__name__ + ": " + str(error)[:300]
                        raise
                    finally:
                        transport_batches.append(
                            {
                                "commands": len(commands),
                                "wall_ms": (time.perf_counter() - started) * 1000,
                                "cpu_ms": (time.thread_time() - cpu) * 1000,
                                "finished_at": time.time(),
                                "error": failure,
                            }
                        )

                batcher._send = measured_send
            yield

    app.router.lifespan_context = lifespan

    async def diagnostics() -> dict[str, Any]:
        metrics = getattr(app.state, "redis_metrics", None)
        if metrics is not None:
            for _ in range(1000):
                if all(row.completed for row in metrics.recent):
                    break
                await asyncio.sleep(0.01)
        await app.state.usage_logger.flush()
        return {
            "process_cpu_seconds": time.process_time(),
            "transport_batches": list(transport_batches),
            "metrics": metrics.snapshot(1000) if metrics is not None else {},
            "runtime_counters": dict(app.state.redis.counters) if metrics is not None else {},
            "accounting_counters": dict(app.state.limits.counters) if metrics is not None else {},
        }

    async def guard() -> dict[str, Any]:
        runtime = app.state.redis
        return {
            "active": time.monotonic() < runtime.blocked_until,
            "counters": dict(runtime.counters),
        }

    # Local benchmark workers only; this route is never part of the gateway application.
    app.add_api_route("/_benchmark/drain", diagnostics, methods=["POST"])
    app.add_api_route("/_benchmark/guard", guard)
    with asyncio.Runner(loop_factory=measurement_loop) as runner:
        runner.run(
            uvicorn.Server(
                uvicorn.Config(
                    app,
                    host="127.0.0.1",
                    port=args.port,
                    access_log=False,
                    log_level="warning",
                    lifespan="on",
                )
            ).serve()
        )


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


@asynccontextmanager
async def servers(
    source: Path, config: Path, count: int = 1, *, readiness_attempts: int = 400
) -> AsyncIterator[list[httpx.AsyncClient]]:
    processes: list[subprocess.Popen[bytes]] = []
    clients = []
    with tempfile.TemporaryFile() as diagnostic:
        try:
            for _ in range(count):
                port = free_port()
                processes.append(
                    subprocess.Popen(  # noqa: ASYNC220
                        [
                            sys.executable,
                            str(SCRIPT),
                            "--serve",
                            "--source",
                            str(source),
                            "--config",
                            str(config),
                            "--port",
                            str(port),
                        ],
                        cwd=source,
                        stdout=diagnostic,
                        stderr=diagnostic,
                    )
                )
                client = httpx.AsyncClient(
                    base_url=f"http://127.0.0.1:{port}", timeout=30, trust_env=False
                )
                clients.append(client)
                last_readiness = "No readiness response"
                for _ in range(readiness_attempts):
                    try:
                        response = await client.get("/readyz")
                        last_readiness = f"{response.status_code}: {response.text}"
                        if response.status_code == 200:
                            break
                    except httpx.HTTPError as error:
                        last_readiness = type(error).__name__
                    if processes[-1].poll() is not None:
                        diagnostic.seek(0)
                        raise RuntimeError(
                            f"Worker exited {processes[-1].returncode}: "
                            + diagnostic.read().decode(errors="replace")
                        )
                    await asyncio.sleep(0.025)
                else:
                    diagnostic.seek(0)
                    raise RuntimeError(
                        f"Worker readiness timed out ({last_readiness}): "
                        + diagnostic.read().decode(errors="replace")
                    )
            yield clients
        finally:
            for client in clients:
                await client.aclose()
            for process in processes:
                process.terminate()
            for process in processes:
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()


PAYLOAD = {"model": "bench", "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 1}


async def load(
    clients: list[httpx.AsyncClient],
    key: str,
    count: int = 200,
    concurrency: int = 20,
) -> dict[str, Any]:
    gate = asyncio.Semaphore(concurrency)
    samples: list[dict[str, Any]] = []
    start = time.perf_counter()

    async def request(index: int) -> None:
        async with gate:
            before = time.perf_counter()
            response = await clients[index % len(clients)].post(
                "/v1/chat/completions", json=PAYLOAD, headers={"Authorization": "Bearer " + key}
            )
            samples.append(
                {
                    "start_seconds": before - start,
                    "latency_ms": (time.perf_counter() - before) * 1000,
                    "status": response.status_code,
                    "rate_headers": {
                        k: v for k, v in response.headers.items() if k.startswith("x-ratelimit")
                    },
                }
            )

    await asyncio.gather(*(request(i) for i in range(count)))
    elapsed = time.perf_counter() - start
    from scripts.benchmark_phase4 import summary

    return {
        "samples": samples,
        "elapsed_seconds": elapsed,
        "admitted": sum(s["status"] == 200 for s in samples),
        "errors": sum(s["status"] not in (200, 429) for s in samples),
        **summary([s["latency_ms"] for s in samples], elapsed),
    }


async def outage_trial(client: httpx.AsyncClient, key: str, redis_client: Any) -> dict[str, Any]:
    """Continuous offered load throughout kill, fixed wait, restart and recovery."""
    from redis.exceptions import RedisError

    from scripts.benchmark_phase4 import summary

    start = time.perf_counter()
    stop = asyncio.Event()
    samples: list[dict[str, Any]] = []
    guard_samples: list[dict[str, Any]] = []

    async def request() -> None:
        before = time.perf_counter()
        response = await client.post(
            "/v1/chat/completions", json=PAYLOAD, headers={"Authorization": "Bearer " + key}
        )
        samples.append(
            {
                "start_seconds": before - start,
                "end_seconds": time.perf_counter() - start,
                "latency_ms": (time.perf_counter() - before) * 1000,
                "status": response.status_code,
                "enforced": response.headers.get("X-RateLimit-Limit-Requests") == "1000000",
            }
        )

    async def continuous() -> None:
        pending = []
        while not stop.is_set():
            pending.append(asyncio.create_task(request()))
            await asyncio.sleep(0.05)
        await asyncio.gather(*pending)

    async def observe_guard() -> None:
        while not stop.is_set():
            state = (await client.get("/_benchmark/guard")).json()
            guard_samples.append({"seconds": time.perf_counter() - start, **state})
            await asyncio.sleep(0.01)

    async def compose(*arguments: str) -> None:
        if docker_socket := os.getenv("BENCHMARK_DOCKER_SOCKET"):
            container = os.getenv("BENCHMARK_REDIS_CONTAINER", "llm-gateway-redis-1")
            action = "kill?signal=KILL" if arguments[0] == "kill" else "start"
            transport = httpx.AsyncHTTPTransport(uds=docker_socket)
            async with httpx.AsyncClient(transport=transport, timeout=30) as control:
                response = await control.post(f"http://docker/containers/{container}/{action}")
                response.raise_for_status()
            return
        await asyncio.to_thread(
            subprocess.run,
            ["docker", "compose", *arguments],
            cwd=ROOT.parent,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    traffic = asyncio.create_task(continuous())
    observing = asyncio.create_task(observe_guard())
    await asyncio.sleep(2)
    killed = time.perf_counter() - start
    try:
        await compose("kill", "redis")
        await asyncio.sleep(3)
    finally:
        recovery = asyncio.create_task(compose("up", "-d", "--wait", "redis"))
        for _ in range(500):
            try:
                if await redis_client.ping():
                    break
            except (RedisError, OSError):
                pass
            await asyncio.sleep(0.02)
        else:
            raise RuntimeError("Redis did not recover")
        restored = time.perf_counter() - start
        await recovery
        await asyncio.sleep(2)
        stop.set()
        await traffic
        await observing
    groups = {
        "baseline": [s for s in samples if s["start_seconds"] < killed],
        "outage": [s for s in samples if killed <= s["start_seconds"] < restored],
        "recovered": [s for s in samples if s["start_seconds"] >= restored],
    }
    results: dict[str, Any] = {
        "samples": samples,
        "kill_seconds": killed,
        "redis_available_seconds": restored,
        "requested_down_seconds": 3,
        "offered_rps": 20,
        "guard_samples": guard_samples,
        "guard_trip_seconds_after_kill": next(
            (
                s["seconds"] - killed
                for s in guard_samples
                if s["seconds"] >= killed and s["active"]
            ),
            None,
        ),
    }
    for group, values in groups.items():
        results[group] = {
            **summary(
                [s["latency_ms"] for s in values],
                max(0.001, values[-1]["end_seconds"] - values[0]["start_seconds"]),
            ),
            "requests": len(values),
            "client_errors": sum(s["status"] != 200 for s in values),
        }
    results["limits_resume_seconds"] = (
        min(s["end_seconds"] for s in samples if s["enforced"] and s["start_seconds"] >= restored)
        - restored
    )
    return results


async def main(args: argparse.Namespace) -> None:
    from pydantic import SecretStr
    from sqlalchemy import func, select, text

    from app.core.config import Settings
    from app.db.models import Base, RequestLog, Tenant
    from app.db.session import Database
    from app.registry.models import ModelRegistry
    from app.services import limit_scripts
    from app.services.admin import AdminService
    from app.services.limits import LimitService, period_bounds
    from app.services.redis_runtime import RedisRuntime

    raw: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "baseline": str(args.phase4_source),
        "trials": [],
        "command": sys.argv,
        "redis_command_timeout": 0.025,
        "redis_connect_timeout": 0.025,
        "warmup_requests_per_worker": 3,
        "requests": args.requests,
        "concurrency": args.concurrency,
        "topology": args.topology,
        "linux_loop": "uvloop",
        "windows_loop": "MeasurementLoop (selector/perf_counter)",
        "budget_counter_preinitialized": True,
        "api_source": str(ROOT),
        "result_storage": str(args.output),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "process_hostname": socket.gethostname(),
    }
    if args.resume_results:
        raw = json.loads(args.output.read_text())
        assert len(raw["trials"]) == args.pairs * 2
        assert raw["topology"] == args.topology
        raw["verification_resumed_at"] = datetime.now(UTC).isoformat()
        raw["verification_resume_command"] = sys.argv
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        model_path = folder / "models.yaml"
        model_path.write_text(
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
        settings = Settings(
            models_path=model_path,
            db_schema="bench51_" + uuid4().hex,
            redis_prefix="bench51_" + uuid4().hex,
            log_level="CRITICAL",
            admin_token=SecretStr("benchmark-admin-" + "a" * 32),
            key_hash_secret=SecretStr("benchmark-hash-" + "b" * 32),
            database_url=SecretStr(
                os.getenv(
                    "TEST_DATABASE_URL",
                    "postgresql+asyncpg://gateway:gateway-dev-password@127.0.0.1:55432/gateway_test",
                )
            ),
            default_rpm=1_000_000,
            default_tpm=1_000_000,
            reservation_reaper_interval=10,
            budget_reconcile_interval=3600,
            redis_command_timeout=0.025,
            redis_connect_timeout=0.025,
        )
        database = Database(settings)
        redis = RedisRuntime(settings)
        config_path = folder / "settings.json"

        def save_config() -> None:
            values = settings.model_dump(mode="json")
            for name in ("database_url", "redis_url", "admin_token", "key_hash_secret"):
                values[name] = getattr(settings, name).get_secret_value()
            config_path.write_text(json.dumps(values))

        async def reset_counters() -> None:
            # Control-plane cleanup is idempotent; measured HTTP requests are never retried.
            for attempt in range(5):
                try:
                    keys = [
                        key async for key in redis.client.scan_iter(settings.redis_prefix + ":*")
                    ]
                    if keys:
                        await redis.client.delete(*keys)
                    return
                except (RedisError, OSError):
                    if attempt == 4:
                        raise
                    await asyncio.sleep(0.05)

        async def warm(clients: list[httpx.AsyncClient]) -> None:
            for client in clients:
                await load([client], key.key, 3, 1)
                await client.post("/_benchmark/drain")
            await asyncio.sleep(1.1)

        async def initialize_budget() -> None:
            # Administrative budget initialization precedes the measured hot path.
            # Cold rebuild contention has separate real-Redis correctness tests.
            for name, source in (
                ("acquire", limit_scripts.ACQUIRE),
                ("initialize", limit_scripts.INITIALIZE),
            ):
                await redis.load(name, source)
            limits = LimitService(
                redis, database.sessions, settings, ModelRegistry.load(model_path)
            )
            for _ in range(100):
                if await limits.initialize(key.tenant_id, period_bounds(datetime.now(UTC))[0]):
                    return
                await asyncio.sleep(0.1)
            raise RuntimeError("Budget setup did not become healthy")

        try:
            async with database.engine.begin() as connection:
                await connection.execute(text(f'CREATE SCHEMA "{settings.db_schema}"'))
                await connection.run_sync(Base.metadata.create_all)
            service = AdminService(database.sessions, settings, ModelRegistry.load(model_path))
            key = await service.seed()
            async with database.sessions.begin() as session:
                tenant = await session.get(Tenant, key.tenant_id)
                assert tenant is not None
                tenant.monthly_budget = Decimal("100000")
            save_config()
            await initialize_budget()
            for trial in range(0 if args.resume_results else args.pairs):
                for phase in [4, 5] if trial % 2 == 0 else [5, 4]:
                    async with servers(
                        args.phase4_source if phase == 4 else ROOT, config_path
                    ) as clients:
                        await clients[0].get(
                            "/v1/models", headers={"Authorization": "Bearer " + key.key}
                        )
                        await warm(clients)
                        before = (await clients[0].post("/_benchmark/drain")).json()
                        server_before = await redis.client.info("commandstats")
                        measurement = await load(clients, key.key, args.requests, args.concurrency)
                        diagnostic = (await clients[0].post("/_benchmark/drain")).json()
                        measurement["diagnostics"] = diagnostic
                        measurement["server_commandstats_before"] = server_before
                        measurement["server_commandstats_after"] = await redis.client.info(
                            "commandstats"
                        )
                        measurement["server_slowlog"] = [
                            {
                                k: v.decode(errors="replace") if isinstance(v, bytes) else v
                                for k, v in entry.items()
                            }
                            for entry in await redis.client.slowlog_get(128)
                        ]
                        measurement["worker_cpu_ms_per_request"] = (
                            (diagnostic["process_cpu_seconds"] - before["process_cpu_seconds"])
                            * 1000
                            / args.requests
                        )
                        measurement["new_redis_errors"] = diagnostic["runtime_counters"].get(
                            "errors", 0
                        ) - before["runtime_counters"].get("errors", 0)
                        measurement["fail_open_events"] = diagnostic["accounting_counters"].get(
                            "skipped_rate_accounting", 0
                        ) - before["accounting_counters"].get("skipped_rate_accounting", 0)
                        measurement["enforced"] = phase == 4 or all(
                            sample["rate_headers"].get("x-ratelimit-limit-requests") == "1000000"
                            for sample in measurement["samples"]
                        )
                        measurement["healthy"] = (
                            measurement["enforced"]
                            and measurement["new_redis_errors"] == 0
                            and measurement["admitted"] == args.requests
                        )
                        raw["trials"].append({"trial": trial, "phase": phase, **measurement})
                        args.output.write_text(json.dumps(raw, indent=2))
                    print(
                        f"pair={trial + 1} phase={phase} mean_ms={measurement['mean_ms']:.3f} "
                        f"healthy={measurement['healthy']} "
                        f"errors={measurement['new_redis_errors']} "
                        f"fail_open={measurement['fail_open_events']}",
                        flush=True,
                    )
            differences = [
                next(t["mean_ms"] for t in raw["trials"] if t["trial"] == i and t["phase"] == 5)
                - next(t["mean_ms"] for t in raw["trials"] if t["trial"] == i and t["phase"] == 4)
                for i in range(args.pairs)
            ]
            delta = statistics.mean(differences)
            margin = (
                2.776445105 * statistics.stdev(differences) / (5**0.5) if args.pairs == 5 else None
            )
            raw["paired_difference"] = {
                "mean_ms": delta,
                "ci95_ms": [delta - margin, delta + margin] if margin is not None else None,
                "valid_enforcement": all(t["healthy"] for t in raw["trials"]),
            }
            if args.happy_only:
                raw["finished_at"] = datetime.now(UTC).isoformat()
                return
            for kind in ("rpm", "tpm"):
                for workers in (1, 2):
                    await reset_counters()
                    settings.default_rpm = 100 if kind == "rpm" else 0
                    settings.default_tpm = 200 if kind == "tpm" else 1_000_000
                    save_config()
                    await initialize_budget()
                    async with servers(ROOT, config_path, workers) as clients:
                        await warm(clients)
                        # Reset rate buckets only: preserve the initialized budget counter.
                        buckets = [
                            k
                            async for k in redis.client.scan_iter(settings.redis_prefix + ":*")
                            if ":budget:" not in k
                        ]
                        if buckets:
                            await redis.client.delete(*buckets)
                        name = f"accuracy_{kind}_{workers}_processes"
                        accuracy = await load(clients, key.key, 500, 40)
                        raw[name] = accuracy
                        allowed = (100 if kind == "rpm" else 200) + int(
                            (100 if kind == "rpm" else 200) * accuracy["elapsed_seconds"] / 60
                        )
                        accuracy["allowed_upper_bound"] = allowed
                        accuracy["actual_tokens_per_success"] = 2
                        accuracy["within_bound"] = (
                            accuracy["admitted"] * (2 if kind == "tpm" else 1) <= allowed
                        )
                        accuracy["fail_open_events"] = sum(
                            s["rate_headers"].get(
                                "x-ratelimit-limit-tokens"
                                if kind == "tpm"
                                else "x-ratelimit-limit-requests"
                            )
                            != ("200" if kind == "tpm" else "100")
                            for s in accuracy["samples"]
                        )
            print("accuracy complete", flush=True)
            await reset_counters()
            settings.default_rpm = 1_000_000
            settings.default_tpm = 1_000_000
            save_config()
            await initialize_budget()
            async with servers(ROOT, config_path) as clients:
                await warm(clients)
                raw["outage"] = await outage_trial(clients[0], key.key, redis.client)
                await clients[0].post("/_benchmark/drain")
                response = await clients[0].post(
                    f"/admin/tenants/{key.tenant_id}/budget/reconcile",
                    headers={"Authorization": "Bearer " + settings.admin_token.get_secret_value()},
                )
                response.raise_for_status()
                raw["outage"]["reconciliation"] = response.json()
                repaired = await clients[0].post(
                    f"/admin/tenants/{key.tenant_id}/budget/reconcile",
                    headers={"Authorization": "Bearer " + settings.admin_token.get_secret_value()},
                )
                repaired.raise_for_status()
                raw["outage"]["reconciliation_after_repair"] = repaired.json()
            print("outage complete", flush=True)
            # Reset logs and counters for the independent known-cost workload.
            from app.schemas.admin import KeyCreate

            key2 = await service.create_key(key.tenant_id, KeyCreate(name="budget"))
            async with database.sessions.begin() as session:
                await session.execute(text("DELETE FROM request_attempts"))
                await session.execute(text("DELETE FROM request_logs"))
            await reset_counters()
            await initialize_budget()
            async with servers(ROOT, config_path) as clients:
                headers = {"Authorization": "Bearer " + key2.key}
                for _ in range(20):
                    assert (
                        await clients[0].post("/v1/chat/completions", json=PAYLOAD, headers=headers)
                    ).status_code == 200
                for _ in range(5):
                    assert (
                        await clients[0].post(
                            "/v1/chat/completions",
                            json=PAYLOAD,
                            headers={**headers, "X-Mock-Failure": "bad_request"},
                        )
                    ).status_code == 400
                for _ in range(5):
                    async with clients[0].stream(
                        "POST",
                        "/v1/chat/completions",
                        json={**PAYLOAD, "stream": True, "max_tokens": 100},
                        headers={**headers, "X-Mock-Failure": "stall_2_1000"},
                    ) as response:
                        async for line in response.aiter_lines():
                            if '"content":"Mock ' in line:
                                break
                await asyncio.sleep(0.5)
                await clients[0].post("/_benchmark/drain")
                period = period_bounds(datetime.now(UTC))[0]
                counter = (
                    f"{settings.redis_prefix}:{{{key.tenant_id}}}:budget:{period:%Y-%m}:counter"
                )
                spend = await cast(Awaitable[str | None], redis.client.hget(counter, "spend"))
                async with database.sessions() as session:
                    db_sum = await session.scalar(select(func.sum(RequestLog.cost)))
                    records = list(await session.scalars(select(RequestLog)))
                # Mock normal usage is deterministic: 1 prompt token and one completion token.
                # Partial stream byte estimator: prompt=7, generated 'Mock '=5 bytes => 2 tokens.
                expected = Decimal("0.000003") * 20 + Decimal("0.000011") * 5
                raw["budget_accuracy"] = {
                    "expected": str(expected),
                    "redis": str(Decimal(spend or "0") / 100_000_000),
                    "request_logs": str(db_sum),
                    "records": [
                        {
                            "status": r.status,
                            "cost": str(r.cost),
                            "prompt_tokens": r.prompt_tokens,
                            "completion_tokens": r.completion_tokens,
                            "usage_estimated": r.usage_estimated,
                        }
                        for r in records
                    ],
                }
            raw["finished_at"] = datetime.now(UTC).isoformat()
        finally:
            args.output.write_text(json.dumps(raw, indent=2))
            try:
                await reset_counters()
            finally:
                await redis.close()
                try:
                    async with database.engine.begin() as connection:
                        await connection.execute(
                            text(f'DROP SCHEMA "{settings.db_schema}" CASCADE')
                        )
                finally:
                    await database.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--pairs", type=int, default=5)
    parser.add_argument("--happy-only", action="store_true")
    parser.add_argument("--resume-results", action="store_true")
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--topology", choices=["A", "B"], default="B")
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--phase4-source", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "benchmark-phase51.json")
    options = parser.parse_args()
    if options.serve:
        serve(options)
    else:
        assert options.phase4_source is not None
        options.phase4_source = options.phase4_source.resolve()
        with asyncio.Runner(loop_factory=measurement_loop) as runner:
            runner.run(main(options))
