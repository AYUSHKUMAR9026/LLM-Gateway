"""Transport-only measurements; gateway settings are not modified by this probe."""

import argparse
import asyncio
import json
import platform
import statistics
import time
from pathlib import Path
from typing import Any

import redis
from redis.asyncio import Redis


async def ping_samples(url: str, count: int) -> dict[str, Any]:
    client: Redis = Redis.from_url(
        url, socket_timeout=1, socket_connect_timeout=1, decode_responses=True
    )
    try:
        await client.ping()
        samples = []
        for _ in range(count):
            started = time.perf_counter()
            await client.ping()
            samples.append((time.perf_counter() - started) * 1000)
        ordered = sorted(samples)
        pool: Any = client.connection_pool
        connection = await pool.get_connection()
        parser = type(connection._parser).__name__
        await client.connection_pool.release(connection)
        return {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "redis_py": redis.__version__,
            "parser": parser,
            "event_loop": type(asyncio.get_running_loop()).__name__,
            "samples_ms": samples,
            "mean_ms": statistics.mean(samples),
            **{
                f"p{percent}_ms": ordered[int(percent / 100 * (count - 1))]
                for percent in (50, 95, 99)
            },
            "probe_socket_timeout_seconds": 1,
            "note": "Transport probe is uncensored at 25ms; gateway timeouts remain 25ms.",
        }
    finally:
        await client.aclose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="redis://127.0.0.1:56379/0")
    parser.add_argument("--count", type=int, default=1000)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--selector", action="store_true")
    args = parser.parse_args()
    if args.selector:
        from scripts.benchmark_phase4 import MeasurementLoop

        with asyncio.Runner(loop_factory=MeasurementLoop) as runner:
            result = runner.run(ping_samples(args.url, args.count))
    else:
        result = asyncio.run(ping_samples(args.url, args.count))
    if args.output:
        args.output.write_text(json.dumps(result, indent=2), newline="\n")
    print(json.dumps({k: v for k, v in result.items() if k != "samples_ms"}))
