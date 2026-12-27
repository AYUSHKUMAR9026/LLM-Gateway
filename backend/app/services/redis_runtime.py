"""Bounded Redis calls and a local failure guard; no secrets enter diagnostics."""

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar, cast

from redis.asyncio import ConnectionPool, Redis
from redis.asyncio.connection import Connection
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import NoScriptError, RedisError, ResponseError
from redis.exceptions import TimeoutError as RedisTimeoutError

from app.core.config import Settings
from app.core.errors import GatewayError
from app.services.redis_batch import ScriptBatcher
from app.services.redis_metrics import OPERATION, RedisMetrics

T = TypeVar("T")


class MeasuredRedis(Redis):
    def __init__(self, *, metrics: RedisMetrics, connection_pool: ConnectionPool) -> None:
        super().__init__(connection_pool=connection_pool)
        self.metrics = metrics

    async def execute_command(self, *args: Any, **options: Any) -> Any:
        started = time.perf_counter()
        execute = cast(Callable[..., Awaitable[Any]], super().execute_command)
        try:
            return await execute(*args, **options)
        finally:
            self.metrics.record(str(args[0]), (time.perf_counter() - started) * 1000)


class RedisRuntime:
    def __init__(self, settings: Settings, metrics: RedisMetrics | None = None) -> None:
        self.settings = settings
        self.pool = ConnectionPool.from_url(
            settings.redis_url.get_secret_value(),
            max_connections=settings.redis_pool_size,
            socket_timeout=settings.redis_command_timeout,
            socket_connect_timeout=settings.redis_connect_timeout,
            decode_responses=True,
        )
        self.metrics = metrics if metrics is not None else RedisMetrics()
        self.client: Redis = MeasuredRedis(connection_pool=self.pool, metrics=self.metrics)
        self.batcher = ScriptBatcher(self.client, settings.redis_command_timeout)
        self.errors = 0
        self.blocked_until = 0.0
        self.connected = False
        self.counters: Counter[str] = Counter()
        self._last_log = float("-inf")
        self.scripts: dict[str, tuple[str, str]] = {}

    async def call(
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        command_timeout: bool = True,
        bypass_guard: bool = False,
    ) -> T | None:
        if (
            not bypass_guard
            and self.settings.redis_fail_open
            and time.monotonic() < self.blocked_until
        ):
            self.counters["guard_skipped"] += 1
            return None
        try:
            async with asyncio.timeout(
                self.settings.redis_command_timeout if command_timeout else None
            ):
                result = await operation()
            self.connected = True
            self.errors = 0
            self.blocked_until = 0.0
            return result
        except (RedisError, TimeoutError, OSError) as error:
            self.connected = False
            self.errors += 1
            self.counters["errors"] += 1
            kind = (
                "timeout"
                if isinstance(error, (TimeoutError, RedisTimeoutError))
                else "connection"
                if isinstance(error, (RedisConnectionError, OSError))
                else "script"
                if isinstance(error, ResponseError)
                else "other"
            )
            self.counters["errors:" + kind] += 1
            self.counters["fail_open" if self.settings.redis_fail_open else "fail_closed"] += 1
            if self.errors >= self.settings.redis_error_threshold:
                self.blocked_until = time.monotonic() + self.settings.redis_cooldown_seconds
            if time.monotonic() - self._last_log >= self.settings.redis_cooldown_seconds:
                logging.getLogger("gateway").warning(
                    "redis_unavailable",
                    extra={
                        "fail_open": self.settings.redis_fail_open,
                        "error_kind": kind,
                        "operation": OPERATION.get() or "command",
                    },
                )
                self._last_log = time.monotonic()
            if not self.settings.redis_fail_open:
                raise GatewayError(
                    503, "Redis accounting is unavailable.", "redis_unavailable"
                ) from None
            return None

    async def lease_command(self, command: str, *args: str | int) -> int | None:
        """Run idempotent concurrency lease operations on the bounded socket I/O worker."""
        release = command == "ZREM"
        token = OPERATION.set("concurrency_release" if release else "concurrency_reserve")

        async def send() -> int:
            started = time.perf_counter()
            try:
                return int(await self.batcher.execute_command(command, *args))
            finally:
                self.metrics.record(
                    command,
                    (time.perf_counter() - started) * 1000,
                    "settle" if release else "admission",
                )

        async def invoke() -> int:
            try:
                return await send()
            except (RedisConnectionError, RedisTimeoutError, TimeoutError, OSError):
                self.counters["lease_retries"] += 1
                return await send()

        try:
            return await self.call(invoke, command_timeout=False, bypass_guard=release)
        finally:
            OPERATION.reset(token)

    async def load(self, name: str, source: str) -> None:
        import hashlib

        self.scripts[name] = (hashlib.sha1(source.encode()).hexdigest(), source)
        await self.call(lambda: self.client.script_load(source))

    async def script(self, name: str, keys: list[str], args: list[str | int]) -> object | None:
        sha, source = self.scripts[name]

        async def invoke() -> object:
            try:
                if name in ("combined", "top_up"):
                    started = time.perf_counter()
                    try:
                        return await self.batcher.execute(sha, keys, args)
                    finally:
                        self.metrics.record(
                            "EVALSHA",
                            (time.perf_counter() - started) * 1000,
                            "admission"
                            if name == "top_up" or (args and args[0] == "reserve")
                            else "settle",
                        )
                return await cast(
                    Awaitable[object],
                    self.client.evalsha(sha, len(keys), *keys, *map(str, args)),
                )
            except NoScriptError:
                self.counters["noscript_fallbacks"] += 1
                async with asyncio.timeout(self.settings.redis_command_timeout):
                    return await cast(
                        Awaitable[object],
                        self.client.eval(source, len(keys), *keys, *map(str, args)),
                    )

        token = OPERATION.set(name)
        try:
            # The batch owns its 25 ms transport deadline, starting when dispatched.
            # Starting another timer before call_soon runs counts HTTP scheduling as
            # Redis failure, even when the command itself completes within its deadline.
            return await self.call(invoke, command_timeout=name not in ("combined", "top_up"))
        finally:
            OPERATION.reset(token)

    async def ready(self) -> bool:
        try:
            return bool(await self.call(self.client.ping))
        except GatewayError:
            return False

    async def prewarm(self) -> None:
        """Hold distinct connections until the startup pool is warm; never delay admission."""
        try:
            await self.batcher.prewarm(self.settings.redis_prewarm_connections)
        except (RedisError, TimeoutError, OSError):
            self.counters["prewarm_errors"] += 1
        held = []
        try:
            for _ in range(
                min(self.settings.redis_prewarm_connections, self.settings.redis_pool_size)
            ):
                for attempt in range(5):
                    try:
                        async with asyncio.timeout(self.settings.redis_command_timeout):
                            acquire = cast(
                                Callable[[], Awaitable[Connection]], self.pool.get_connection
                            )
                            held.append(await acquire())
                        break
                    except (RedisError, TimeoutError, OSError):
                        self.counters["prewarm_errors"] += 1
                        if attempt == 4:
                            return
                        await asyncio.sleep(0.01)
        finally:
            for connection in held:
                await self.pool.release(connection)

    async def close(self) -> None:
        await self.batcher.close()
        for close in (self.client.aclose, self.pool.aclose):
            try:
                await close()
            except (RedisError, OSError):
                self.counters["close_errors"] += 1
