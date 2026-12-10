"""Separate disposable Redis cache; the accounting Redis never holds response content."""

import time
from collections import Counter
from typing import Any

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import Settings
from app.services.redis_batch import ScriptBatcher
from app.services.redis_metrics import OPERATION, RedisMetrics


class CacheRedis:
    def __init__(self, settings: Settings, metrics: RedisMetrics) -> None:
        self.settings, self.metrics = settings, metrics
        self.client: Redis = Redis.from_url(
            settings.cache_redis_url.get_secret_value(),
            socket_timeout=settings.cache_command_timeout,
            socket_connect_timeout=settings.cache_command_timeout,
            decode_responses=False,
        )
        self.batcher = ScriptBatcher(self.client, settings.cache_command_timeout)
        self.counters: Counter[str] = Counter()
        self.errors = 0
        self.blocked_until = 0.0

    async def start(self) -> None:
        try:
            await self.batcher.prewarm(1)
        except (RedisError, OSError):
            self.counters["startup_errors"] += 1

    async def command(self, name: str, *args: Any) -> Any:
        if time.monotonic() < self.blocked_until:
            self.counters["guard_skipped"] += 1
            return None
        started = time.perf_counter()
        token = OPERATION.set("cache")
        try:
            result = await self.batcher.execute_command(name, *args)
            self.errors = 0
            return result
        except (RedisError, TimeoutError, OSError):
            self.errors += 1
            self.counters["errors"] += 1
            if self.errors >= self.settings.cache_error_threshold:
                self.blocked_until = time.monotonic() + self.settings.cache_cooldown_seconds
            return None
        finally:
            self.metrics.record(name, (time.perf_counter() - started) * 1000)
            OPERATION.reset(token)

    async def close(self) -> None:
        await self.batcher.close()
        await self.client.aclose()
