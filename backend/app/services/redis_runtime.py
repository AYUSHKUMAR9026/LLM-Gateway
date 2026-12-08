"""Bounded Redis calls and a local failure guard; no secrets enter diagnostics."""

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import TypeVar, cast

from redis.asyncio import ConnectionPool, Redis
from redis.exceptions import NoScriptError, RedisError

from app.core.config import Settings
from app.core.errors import GatewayError

T = TypeVar("T")


class RedisRuntime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.pool = ConnectionPool.from_url(
            settings.redis_url.get_secret_value(),
            max_connections=settings.redis_pool_size,
            socket_timeout=settings.redis_command_timeout,
            socket_connect_timeout=settings.redis_connect_timeout,
            decode_responses=True,
        )
        self.client: Redis = Redis(connection_pool=self.pool)
        self.errors = 0
        self.blocked_until = 0.0
        self.connected = False
        self.counters: Counter[str] = Counter()
        self._last_log = float("-inf")
        self.scripts: dict[str, tuple[str, str]] = {}

    async def call(self, operation: Callable[[], Awaitable[T]]) -> T | None:
        if self.settings.redis_fail_open and time.monotonic() < self.blocked_until:
            self.counters["guard_skipped"] += 1
            return None
        try:
            async with asyncio.timeout(self.settings.redis_command_timeout):
                result = await operation()
            self.connected = True
            self.errors = 0
            return result
        except (RedisError, TimeoutError, OSError):
            self.connected = False
            self.errors += 1
            self.counters["errors"] += 1
            if self.errors >= self.settings.redis_error_threshold:
                self.blocked_until = time.monotonic() + self.settings.redis_cooldown_seconds
            if time.monotonic() - self._last_log >= self.settings.redis_cooldown_seconds:
                logging.getLogger("gateway").warning(
                    "redis_unavailable", extra={"fail_open": self.settings.redis_fail_open}
                )
                self._last_log = time.monotonic()
            if not self.settings.redis_fail_open:
                raise GatewayError(
                    503, "Redis accounting is unavailable.", "redis_unavailable"
                ) from None
            return None

    async def load(self, name: str, source: str) -> None:
        import hashlib

        self.scripts[name] = (hashlib.sha1(source.encode()).hexdigest(), source)
        await self.call(lambda: self.client.script_load(source))

    async def script(self, name: str, keys: list[str], args: list[str | int]) -> object | None:
        sha, source = self.scripts[name]

        async def invoke() -> object:
            try:
                return await cast(
                    Awaitable[object],
                    self.client.evalsha(sha, len(keys), *keys, *map(str, args)),
                )
            except NoScriptError:
                return await cast(
                    Awaitable[object],
                    self.client.eval(source, len(keys), *keys, *map(str, args)),
                )

        return await self.call(invoke)

    async def ready(self) -> bool:
        try:
            return bool(await self.call(self.client.ping))
        except GatewayError:
            return False

    async def close(self) -> None:
        for close in (self.client.aclose, self.pool.aclose):
            try:
                await close()
            except (RedisError, OSError):
                self.counters["close_errors"] += 1
