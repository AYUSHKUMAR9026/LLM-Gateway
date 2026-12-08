"""Diagnostic-only HTTP worker with Redis timing and cProfile; no gateway mutations."""

from __future__ import annotations

import argparse
import asyncio
import cProfile
import json
import logging
import os
import pstats
import sys
import tempfile
import time
from collections import Counter
from contextlib import asynccontextmanager
from contextvars import ContextVar
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from redis.exceptions import RedisError

SCRIPT = Path(__file__).resolve()

TRACE: ContextVar[dict[str, Any] | None] = ContextVar("diagnostic_trace", default=None)


class Recorder:
    def __init__(self) -> None:
        self.collecting = False
        self.requests: list[dict[str, Any]] = []
        self.background: Counter[str] = Counter()
        self.profile: cProfile.Profile | None = None
        self.lag: list[float] = []
        self.slow_callbacks: list[float] = []

    def install(self, app: Any) -> None:
        runtime = app.state.redis
        client = runtime.client
        execute, acquire = client.execute_command, runtime.pool.get_connection

        async def command(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            name = str(args[0])
            if name in ("EVALSHA", "EVAL"):
                name += ":" + next(
                    (n for n, pair in runtime.scripts.items() if args[1] in pair), "unknown"
                )
            trace = TRACE.get()
            try:
                return await execute(*args, **kwargs)
            finally:
                if self.collecting:
                    if trace is None:
                        self.background[name] += 1
                    else:
                        trace["commands"].append(
                            {
                                "name": name,
                                "ms": (time.perf_counter() - started) * 1000,
                                "phase": "after_response"
                                if trace["sent"]
                                else ("after_provider" if trace["provider"] else "before_provider"),
                            }
                        )

        async def connection(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter()
            try:
                return await acquire(*args, **kwargs)
            finally:
                trace = TRACE.get()
                if self.collecting and trace is not None:
                    trace["pool_wait_ms"] += (time.perf_counter() - started) * 1000

        client.execute_command, runtime.pool.get_connection = command, connection
        provider = app.state.gateway.providers["mock"]
        complete = provider.complete

        async def provider_call(*args: Any, **kwargs: Any) -> Any:
            trace = TRACE.get()
            if trace is not None:
                trace["provider"] = True
            return await complete(*args, **kwargs)

        provider.complete = provider_call

    async def ticks(self) -> None:
        while True:
            started = time.perf_counter()
            await asyncio.sleep(0.005)
            if self.collecting:
                self.lag.append(max(0, (time.perf_counter() - started - 0.005) * 1000))


class TraceMiddleware:
    def __init__(self, app: Any, recorder: Recorder) -> None:
        self.app, self.recorder = app, recorder

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["path"] != "/v1/chat/completions":
            await self.app(scope, receive, send)
            return
        trace: dict[str, Any] = {
            "commands": [],
            "pool_wait_ms": 0,
            "provider": False,
            "sent": False,
        }
        token = TRACE.set(trace)
        started = time.perf_counter()

        async def traced_send(message: Any) -> None:
            await send(message)
            if message["type"] == "http.response.start":
                trace["status"] = message["status"]
                trace["response_start_ms"] = (time.perf_counter() - started) * 1000
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                trace["sent"] = True
                trace["response_end_ms"] = (time.perf_counter() - started) * 1000

        try:
            await self.app(scope, receive, traced_send)
        finally:
            if self.recorder.collecting:
                self.recorder.requests.append(trace)
            TRACE.reset(token)


def serve(args: argparse.Namespace) -> None:
    sys.path.insert(0, str(args.source))
    import uvicorn

    from app.core.config import Settings
    from app.main import create_app
    from scripts.benchmark_phase4 import MeasurementLoop

    recorder = Recorder()
    app = create_app(Settings(**json.loads(args.config.read_text())))
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: Any) -> Any:
        async with original_lifespan(app):
            recorder.install(app)
            task = asyncio.create_task(recorder.ticks())
            try:
                yield
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    app.router.lifespan_context = lifespan
    app.add_middleware(TraceMiddleware, recorder=recorder)

    async def start(
        profile: bool = False,
        background: bool = True,
        warm_connections: int = 0,
        debug: bool = False,
    ) -> dict[str, bool]:
        recorder.requests.clear()
        recorder.background.clear()
        recorder.lag.clear()
        if background and app.state.limits.task.done():
            app.state.limits.task = asyncio.create_task(app.state.limits._maintenance())
            app.state.invalidation.stopping = False
            app.state.invalidation.start()
        if not background:
            await app.state.limits.close()
            await app.state.invalidation.close()
        held = []
        try:
            for _ in range(warm_connections):
                for attempt in range(5):
                    try:
                        held.append(
                            await asyncio.wait_for(app.state.redis.pool.get_connection(), 0.025)
                        )
                        break
                    except (TimeoutError, RedisError):
                        if attempt == 4:
                            raise
                        await asyncio.sleep(0.01)
        finally:
            for connection in held:
                await app.state.redis.pool.release(connection)
        if warm_connections:
            await app.state.redis.ready()
        recorder.collecting = True
        if profile:
            asyncio.get_running_loop().set_debug(debug)
            asyncio.get_running_loop().slow_callback_duration = 0.005
            recorder.profile = cProfile.Profile()
            recorder.profile.enable()
        return {"ok": True}

    async def stop() -> dict[str, Any]:
        recorder.collecting = False
        stats = []
        if recorder.profile is not None:
            recorder.profile.disable()
            statistics: Any = pstats.Stats(recorder.profile)
            stats = [
                {
                    "function": str(name),
                    "calls": values[1],
                    "own_seconds": values[2],
                    "cumulative_seconds": values[3],
                }
                for name, values in sorted(
                    statistics.stats.items(), key=lambda item: item[1][2], reverse=True
                )[:100]
            ]
            recorder.profile = None
            asyncio.get_running_loop().set_debug(False)
        await app.state.usage_logger.flush()
        return {
            "requests": recorder.requests,
            "background_commands": dict(recorder.background),
            "event_loop_lag_ms": recorder.lag,
            "profile": stats,
            "runtime_counters": dict(app.state.redis.counters),
            "accounting_counters": dict(app.state.limits.counters),
            "pool_connections": len(app.state.redis.pool._available_connections)
            + len(app.state.redis.pool._in_use_connections),
            "scripts_registered": len(app.state.redis.scripts),
        }

    app.add_api_route("/_diagnostics/start", start, methods=["POST"])
    app.add_api_route("/_diagnostics/stop", stop, methods=["POST"])
    logging.getLogger("asyncio").setLevel(logging.WARNING)
    with asyncio.Runner(loop_factory=MeasurementLoop) as runner:
        runner.run(
            uvicorn.Server(
                uvicorn.Config(
                    app, host="127.0.0.1", port=args.port, access_log=False, log_level="critical"
                )
            ).serve()
        )


async def main(args: argparse.Namespace) -> None:
    from pydantic import SecretStr
    from sqlalchemy import text

    from app.core.config import Settings
    from app.db.models import Base, Tenant
    from app.db.session import Database
    from app.registry.models import ModelRegistry
    from app.services.admin import AdminService
    from scripts import benchmark_phase5 as benchmark

    raw: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        model = folder / "models.yaml"
        model.write_text(
            json.dumps(
                {
                    "models": [
                        {
                            "name": "bench",
                            "provider": "mock",
                            "upstream_model": "echo",
                            "tier": "small",
                            "context_window": 8192,
                            "enabled": True,
                            "input_price_per_1m": "1",
                            "output_price_per_1m": "2",
                        }
                    ]
                }
            )
        )
        settings = Settings(
            models_path=model,
            db_schema="diag_" + uuid4().hex,
            redis_prefix="diag_" + uuid4().hex,
            log_level="CRITICAL",
            admin_token=SecretStr("diagnostic-admin-" + "a" * 32),
            key_hash_secret=SecretStr("diagnostic-hash-" + "b" * 32),
            default_rpm=1_000_000,
            default_tpm=1_000_000,
            reservation_reaper_interval=args.interval,
            database_url=SecretStr(
                os.getenv(
                    "TEST_DATABASE_URL",
                    "postgresql+asyncpg://gateway:gateway-dev-password@127.0.0.1:55432/gateway_test",
                )
            ),
        )
        database = Database(settings)
        config = folder / "settings.json"
        values = settings.model_dump(mode="json")
        for name in ("database_url", "redis_url", "admin_token", "key_hash_secret"):
            values[name] = getattr(settings, name).get_secret_value()
        config.write_text(json.dumps(values))
        original_script = benchmark.SCRIPT
        benchmark.SCRIPT = SCRIPT
        try:
            async with database.engine.begin() as connection:
                await connection.execute(text(f'CREATE SCHEMA "{settings.db_schema}"'))
                await connection.run_sync(Base.metadata.create_all)
            key = await AdminService(database.sessions, settings, ModelRegistry.load(model)).seed()
            async with database.sessions.begin() as session:
                tenant = await session.get(Tenant, key.tenant_id)
                assert tenant is not None
                tenant.monthly_budget = Decimal("100000")
            async with benchmark.servers(benchmark.ROOT, config) as clients:
                client = clients[0]
                await client.get("/v1/models", headers={"Authorization": "Bearer " + key.key})
                for label, params in (
                    ("baseline", {}),
                    ("profiled", {"profile": True}),
                    ("no_background", {"background": False}),
                    ("no_background_prewarmed", {"background": False, "warm_connections": 24}),
                    ("warm_background", {"background": True}),
                    ("warm_profile", {"profile": True, "background": True}),
                ):
                    if (args.single and label != "baseline") or (
                        args.profile_only and label != "profiled"
                    ):
                        continue
                    await asyncio.sleep(1.1)
                    setup = await client.post("/_diagnostics/start", params=params)
                    assert setup.status_code == 200, setup.text
                    measured = await benchmark.load(clients, key.key)
                    trace = (await client.post("/_diagnostics/stop")).json()
                    raw[label] = {"measurement": measured, "trace": trace}
                    print(label, {k: v for k, v in measured.items() if k != "samples"}, flush=True)
        finally:
            benchmark.SCRIPT = original_script
            args.output.write_text(json.dumps(raw, indent=2), newline="\n")
            async with database.engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{settings.db_schema}" CASCADE'))
            await database.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--single", action="store_true")
    parser.add_argument("--profile-only", action="store_true")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--interval", type=float, default=10)
    parser.add_argument("--output", type=Path, default=Path("redis-profile.json"))
    args = parser.parse_args()
    if args.serve:
        serve(args)
    else:
        from scripts.benchmark_phase4 import MeasurementLoop

        with asyncio.Runner(loop_factory=MeasurementLoop) as runner:
            runner.run(main(args))
