"""Uncensored concurrent Redis transport diagnostic, never a gateway benchmark."""

import argparse
import asyncio
import json
import statistics
import time
from collections.abc import Awaitable
from datetime import UTC, datetime
from decimal import Decimal
from typing import cast
from uuid import uuid4

from app.core.auth import AuthContext
from app.core.config import Settings
from app.db.session import Database
from app.registry.models import ModelRegistry
from app.services import limit_scripts
from app.services.limits import Admission, LimitService
from app.services.redis_runtime import RedisRuntime
from scripts.benchmark_phase4 import MeasurementLoop


async def main(args: argparse.Namespace) -> None:
    settings = Settings(
        redis_prefix="probe_" + uuid4().hex,
        redis_command_timeout=args.timeout,
        redis_connect_timeout=args.timeout,
    )
    runtime = RedisRuntime(settings)
    database = Database(settings)
    service = LimitService(
        runtime, database.sessions, settings, ModelRegistry.load(settings.models_path)
    )
    await runtime.ready()
    await runtime.prewarm()
    await runtime.load("combined", limit_scripts.COMBINED)
    context = AuthContext(uuid4(), "probe", uuid4(), None, monthly_budget=Decimal(1000000))
    period = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    keys = service.budget_keys(context.tenant_id, period)
    await cast(Awaitable[int], runtime.client.hset(keys[0], mapping={"spend": 0, "reserved": 0}))
    gate = asyncio.Semaphore(args.concurrency)
    samples: list[float] = []

    async def one() -> None:
        async with gate:
            admission = Admission(context, str(uuid4()), period, 10, 10, [1000000] * 4)
            for mode in ("reserve", "finish"):
                started = time.perf_counter()
                if args.lua:
                    result = await service.combined(admission, mode, 10, 10)
                    admission.rate_reserved = admission.budget_reserved = bool(result)
                else:
                    await runtime.call(runtime.client.ping)
                samples.append((time.perf_counter() - started) * 1000)

    try:
        await asyncio.gather(*(one() for _ in range(500)))
        samples.sort()
        result = {
            "timeout_seconds": args.timeout,
            "lua": args.lua,
            "concurrency": args.concurrency,
            "mean_ms": statistics.mean(samples),
            "p50_ms": samples[499],
            "p95_ms": samples[949],
            "p99_ms": samples[989],
            "max_ms": samples[-1],
            "runtime_counters": dict(runtime.counters),
            "raw_samples_ms": samples,
        }
        if args.output:
            args.output.write_text(json.dumps(result, indent=2))
        print({key: value for key, value in result.items() if key != "raw_samples_ms"})
    finally:
        owned = [key async for key in runtime.client.scan_iter(settings.redis_prefix + ":*")]
        if owned:
            await runtime.client.delete(*owned)
        await runtime.close()
        await database.close()


if __name__ == "__main__":
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument(
        "--timeout",
        type=float,
        default=1,
        help="Uncensored probe timeout; application default remains 25 ms",
    )
    parser.add_argument("--lua", action="store_true")
    parser.add_argument("--output", type=Path)
    with asyncio.Runner(loop_factory=MeasurementLoop) as runner:
        runner.run(main(parser.parse_args()))
