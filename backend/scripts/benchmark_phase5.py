"""Paired HTTP trials and shared-Redis accuracy/outage/budget experiments.

Run without other test/benchmark workloads. Uses an isolated database schema and key prefix.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import httpx

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]


def serve(args: argparse.Namespace) -> None:
    sys.path.insert(0, str(args.source))
    import uvicorn

    from app.core.config import Settings
    from app.main import create_app
    from scripts.benchmark_phase4 import MeasurementLoop

    config = Settings(**json.loads(args.config.read_text()))
    app = create_app(config)
    with asyncio.Runner(loop_factory=MeasurementLoop) as runner:
        runner.run(
            uvicorn.Server(
                uvicorn.Config(
                    app,
                    host="127.0.0.1",
                    port=args.port,
                    access_log=False,
                    log_level="critical",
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
    source: Path, config: Path, count: int = 1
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
                for _ in range(400):
                    try:
                        if (await client.get("/readyz")).status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if processes[-1].poll() is not None:
                        diagnostic.seek(0)
                        raise RuntimeError(diagnostic.read().decode(errors="replace"))
                    await asyncio.sleep(0.025)
                else:
                    raise RuntimeError("Worker readiness timed out")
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

    async def compose(*arguments: str) -> None:
        await asyncio.to_thread(
            subprocess.run,
            ["docker", "compose", *arguments],
            cwd=ROOT.parent,
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    traffic = asyncio.create_task(continuous())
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
    from app.services.admin import AdminService
    from app.services.limits import period_bounds
    from app.services.redis_runtime import RedisRuntime

    raw: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "baseline": str(args.phase4_source),
        "trials": [],
        "command": sys.argv,
        "redis_command_timeout": 0.25,
        "redis_connect_timeout": 0.25,
        "warmup_requests_per_worker": 40,
    }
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
            db_schema="bench5_" + uuid4().hex,
            redis_prefix="bench5_" + uuid4().hex,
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
            reservation_reaper_interval=0.1,
            budget_reconcile_interval=3600,
            redis_command_timeout=0.25,
            redis_connect_timeout=0.25,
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
            keys = [key async for key in redis.client.scan_iter(settings.redis_prefix + ":*")]
            if keys:
                await redis.client.delete(*keys)

        async def warm(clients: list[httpx.AsyncClient]) -> None:
            for client in clients:
                await load([client], key.key, 40, 20)
            await asyncio.sleep(1.1)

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
            for trial in range(5):
                for phase in [4, 5] if trial % 2 == 0 else [5, 4]:
                    async with servers(
                        args.phase4_source if phase == 4 else ROOT, config_path
                    ) as clients:
                        await clients[0].get(
                            "/v1/models", headers={"Authorization": "Bearer " + key.key}
                        )
                        await warm(clients)
                        measurement = await load(clients, key.key)
                        assert measurement["admitted"] == 200, measurement
                        if phase == 5:
                            assert all(
                                sample["rate_headers"].get("x-ratelimit-limit-requests")
                                == "1000000"
                                for sample in measurement["samples"]
                            ), "Redis fail-open invalidates happy-path measurement"
                        raw["trials"].append({"trial": trial, "phase": phase, **measurement})
                    print(
                        f"pair={trial + 1} phase={phase} mean_ms={measurement['mean_ms']:.3f}",
                        flush=True,
                    )
            differences = [
                next(t["mean_ms"] for t in raw["trials"] if t["trial"] == i and t["phase"] == 5)
                - next(t["mean_ms"] for t in raw["trials"] if t["trial"] == i and t["phase"] == 4)
                for i in range(5)
            ]
            delta = statistics.mean(differences)
            margin = 2.776445105 * statistics.stdev(differences) / (5**0.5)
            raw["paired_difference"] = {
                "mean_ms": delta,
                "ci95_ms": [delta - margin, delta + margin],
            }
            await reset_counters()
            settings.default_rpm = 100
            save_config()
            async with servers(ROOT, config_path, 2) as clients:
                await warm(clients)
                await reset_counters()
                raw["accuracy_two_processes"] = await load(clients, key.key, 500, 40)
                accuracy = raw["accuracy_two_processes"]
                accuracy["allowed_upper_bound"] = 100 + int(100 * accuracy["elapsed_seconds"] / 60)
                assert accuracy["admitted"] <= accuracy["allowed_upper_bound"]
            print("accuracy complete", flush=True)
            await reset_counters()
            settings.default_rpm = 0
            settings.default_tpm = 200
            save_config()
            async with servers(ROOT, config_path, 2) as clients:
                await warm(clients)
                await reset_counters()
                raw["tpm_accuracy_two_processes"] = await load(clients, key.key, 500, 40)
                accuracy = raw["tpm_accuracy_two_processes"]
                accuracy["actual_tokens_per_success"] = 2
                accuracy["allowed_token_upper_bound"] = 200 + int(
                    200 * accuracy["elapsed_seconds"] / 60
                )
                assert accuracy["admitted"] * 2 <= accuracy["allowed_token_upper_bound"]
            await reset_counters()
            settings.default_rpm = 1_000_000
            settings.default_tpm = 1_000_000
            save_config()
            async with servers(ROOT, config_path) as clients:
                await warm(clients)
                raw["outage"] = await outage_trial(clients[0], key.key, redis.client)
                await asyncio.sleep(0.5)  # Allow best-effort writer to drain.
                response = await clients[0].post(
                    f"/admin/tenants/{key.tenant_id}/budget/reconcile",
                    headers={"Authorization": "Bearer " + settings.admin_token.get_secret_value()},
                )
                raw["outage"]["reconciliation"] = response.json()
            print("outage complete", flush=True)
            # Independent known-cost workload in a fresh tenant to exclude warmup/previous trials.
            from app.schemas.admin import KeyCreate

            key2 = await service.create_key(key.tenant_id, KeyCreate(name="budget"))
            async with database.sessions.begin() as session:
                await session.execute(text("DELETE FROM request_attempts"))
                await session.execute(text("DELETE FROM request_logs"))
            await reset_counters()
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
            await reset_counters()
            await redis.close()
            async with database.engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{settings.db_schema}" CASCADE'))
            await database.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--phase4-source", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "benchmark-phase5.json")
    options = parser.parse_args()
    if options.serve:
        serve(options)
    else:
        assert options.phase4_source is not None
        options.phase4_source = options.phase4_source.resolve()
        from scripts.benchmark_phase4 import MeasurementLoop

        with asyncio.Runner(loop_factory=MeasurementLoop) as runner:
            runner.run(main(options))
