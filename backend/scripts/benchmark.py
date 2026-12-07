"""Bounded Phase 2 acceptance benchmark: 200 requests, concurrency 20, five paired trials."""

import asyncio
import gc
import json
import logging
import os
import socket
import statistics
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import uvicorn
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import func, select, text

from app.core.config import Settings
from app.db.models import Base, RequestLog
from app.db.session import Database
from app.main import create_app
from app.registry.models import ModelRegistry
from app.services.admin import AdminService


@asynccontextmanager
async def network_client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """Measure real HTTP through Uvicorn; the caller owns the application lifespan."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        listener.setblocking(False)
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=listener.getsockname()[1],
                lifespan="off",
                access_log=False,
                log_level="critical",
            )
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("Benchmark server did not start")
                await asyncio.sleep(0.001)
            async with httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{listener.getsockname()[1]}", trust_env=False
            ) as client:
                yield client
        finally:
            server.should_exit = True
            await task


async def main() -> None:
    settings = Settings(
        app_env="test",
        admin_token=SecretStr("benchmark-admin-" + "a" * 32),
        key_hash_secret=SecretStr("benchmark-hash-" + "b" * 32),
        database_url=SecretStr(
            os.getenv(
                "TEST_DATABASE_URL",
                "postgresql+asyncpg://gateway:gateway-dev-password@127.0.0.1:55432/gateway_test",
            )
        ),
        db_schema="bench_" + uuid4().hex,
        log_level="ERROR",
        openai_api_key=None,
        groq_api_key=None,
        gemini_api_key=None,
    )
    database = Database(settings)
    try:
        async with database.engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{settings.db_schema}"'))
            await connection.run_sync(Base.metadata.create_all)
        key = await AdminService(
            database.sessions, settings, ModelRegistry.load(settings.models_path)
        ).seed()
        app = create_app(settings)
        trials: dict[str, list[dict[str, float]]] = {"disabled": [], "enabled": []}
        saved_ids: set[UUID] = set()
        expected_prompt, expected_completion = 0, 0
        async with app.router.lifespan_context(app):
            logging.getLogger("gateway").setLevel(logging.ERROR)
            async with network_client(app) as client:
                headers = {"Authorization": "Bearer " + key.key}
                payload = {
                    "model": "mock-echo",
                    "messages": [{"role": "user", "content": "benchmark"}],
                }
                await client.get(
                    "/v1/models", headers=headers
                )  # Warm authentication and last-used.
                await app.state.usage_logger.flush()
                for trial in range(5):
                    # Alternate order to avoid attributing warm-up/drift to one mode.
                    for enabled in (False, True) if trial % 2 == 0 else (True, False):
                        settings.usage_logging_enabled = enabled
                        semaphore = asyncio.Semaphore(20)
                        latencies: list[float] = []

                        async def request(
                            gate: asyncio.Semaphore = semaphore, samples: list[float] = latencies
                        ) -> httpx.Response:
                            async with gate:
                                started = time.perf_counter()
                                response = await client.post(
                                    "/v1/chat/completions", headers=headers, json=payload
                                )
                                samples.append((time.perf_counter() - started) * 1000)
                                assert response.status_code == 200, response.text
                                return response

                        # Warm response/schema paths in both modes before the measured batch.
                        warm = await client.post(
                            "/v1/chat/completions", headers=headers, json=payload
                        )
                        if enabled:
                            saved_ids.add(UUID(warm.headers["X-Gateway-Request-ID"]))
                            expected_prompt += warm.json()["usage"]["prompt_tokens"]
                            expected_completion += warm.json()["usage"]["completion_tokens"]
                        await app.state.usage_logger.flush()
                        # Equalize inter-trial garbage; GC remains enabled while timed.
                        gc.collect()
                        started = time.perf_counter()
                        responses = await asyncio.gather(*(request() for _ in range(200)))
                        elapsed = time.perf_counter() - started
                        trials["enabled" if enabled else "disabled"].append(
                            {
                                "mean_ms": statistics.mean(latencies),
                                "p50_ms": statistics.median(latencies),
                                "p95_ms": sorted(latencies)[189],
                                "requests_per_second": 200 / elapsed,
                            }
                        )
                        if enabled:
                            for response in responses:
                                saved_ids.add(UUID(response.headers["X-Gateway-Request-ID"]))
                                expected_prompt += response.json()["usage"]["prompt_tokens"]
                                expected_completion += response.json()["usage"]["completion_tokens"]
                        await app.state.usage_logger.flush()
            async with app.state.database.sessions() as session:
                row = (
                    await session.execute(
                        select(
                            func.count(),
                            func.sum(RequestLog.prompt_tokens),
                            func.sum(RequestLog.completion_tokens),
                            func.sum(RequestLog.cost),
                        ).where(RequestLog.id.in_(saved_ids))
                    )
                ).one()
            assert row[0] == len(saved_ids)
            assert (
                row[1] == expected_prompt and row[2] == expected_completion and row[3] == Decimal(0)
            )
            assert (
                app.state.usage_logger.dropped_records == app.state.usage_logger.failed_records == 0
            )
        summary = {
            mode: {
                metric: round(statistics.median(t[metric] for t in values), 3)
                for metric in values[0]
            }
            for mode, values in trials.items()
        }
        paired_deltas = [
            b["mean_ms"] - a["mean_ms"]
            for a, b in zip(trials["disabled"], trials["enabled"], strict=True)
        ]
        difference = statistics.mean(paired_deltas)
        margin = 2.776445 * statistics.stdev(paired_deltas) / (5**0.5)
        print(
            json.dumps(
                {
                    "requests_per_trial": 200,
                    "concurrency": 20,
                    "paired_trials": 5,
                    "transport": (
                        "loopback HTTP through Uvicorn; real PostgreSQL; "
                        "warm auth; no coverage tracing"
                    ),
                    "summary": summary,
                    "paired_mean_delta_ms": round(difference, 3),
                    "paired_delta_95pct_t_interval_ms": [
                        round(difference - margin, 3),
                        round(difference + margin, 3),
                    ],
                    "trials": trials,
                    "expected_log_rows": len(saved_ids),
                    "persisted_log_rows": row[0],
                    "dropped": 0,
                    "failed": 0,
                },
                indent=2,
            )
        )
    finally:
        async with database.engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{settings.db_schema}" CASCADE'))
        await database.close()


if __name__ == "__main__":
    asyncio.run(main())
