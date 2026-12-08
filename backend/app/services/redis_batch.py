"""Coalesce ready commands behind one pipeline; each Lua call stays atomic."""

import asyncio
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from redis import ConnectionPool, Redis
from redis.asyncio import Redis as AsyncRedis
from redis.asyncio.connection import SSLConnection as AsyncSSLConnection
from redis.asyncio.connection import UnixDomainSocketConnection as AsyncUnixConnection
from redis.backoff import NoBackoff
from redis.connection import AbstractConnection, UnixDomainSocketConnection
from redis.exceptions import RedisError
from redis.retry import Retry

from app.services.redis_connection import DeadlineConnection, DeadlineSSLConnection


@dataclass
class Command:
    sha: str
    keys: list[str]
    args: list[str | int]
    future: asyncio.Future[Any]
    raw: tuple[Any, ...] | None = None


class ScriptBatcher:
    def __init__(self, client: AsyncRedis, timeout: float) -> None:
        # Socket deadlines run on I/O workers, independently of HTTP loop scheduling.
        # A single shared synchronous pool is safe across these worker threads.
        options = dict(client.connection_pool.connection_kwargs)
        options.update(
            socket_timeout=timeout, socket_connect_timeout=timeout, retry=Retry(NoBackoff(), 0)
        )
        workers = 1
        self.resolver = ThreadPoolExecutor(max_workers=1, thread_name_prefix="redis-dns")
        connection_class: type[AbstractConnection]
        if issubclass(client.connection_pool.connection_class, AsyncUnixConnection):
            connection_class = UnixDomainSocketConnection
        else:
            connection_class = (
                DeadlineSSLConnection
                if issubclass(client.connection_pool.connection_class, AsyncSSLConnection)
                else DeadlineConnection
            )
            options["resolver"] = self.resolver
        self.pool = ConnectionPool(
            connection_class=connection_class, max_connections=workers, **options
        )
        self.client: Redis = Redis(connection_pool=self.pool)
        self.executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="redis-io")
        self.pending: deque[Command] = deque()
        self.scheduled: asyncio.Handle | None = None
        self.tasks: set[asyncio.Task[None]] = set()
        self.closed = False

    async def prewarm(self, count: int) -> None:
        def warm() -> None:
            held = []
            try:
                for _ in range(min(count, self.pool.max_connections)):
                    connection: Any = self.pool.get_connection()
                    held.append(connection)
                    connection.send_command("PING")
                    connection.read_response()
            finally:
                for connection in held:
                    self.pool.release(connection)

        await asyncio.get_running_loop().run_in_executor(self.executor, warm)

    async def execute(self, sha: str, keys: list[str], args: list[str | int]) -> Any:
        if self.closed:
            raise RedisError("Script batch closed")
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self.pending.append(Command(sha, keys, args, future))
        if self.scheduled is None and not self.tasks:
            self.scheduled = loop.call_soon(self._launch)
        return await future

    async def execute_command(self, name: str, *args: Any) -> Any:
        if self.closed:
            raise RedisError("Script batch closed")
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self.pending.append(Command("", [], [], future, (name, *args)))
        if self.scheduled is None and not self.tasks:
            self.scheduled = loop.call_soon(self._launch)
        return await future

    def _launch(self) -> None:
        self.scheduled = None
        commands = [self.pending.popleft() for _ in range(min(64, len(self.pending)))]
        commands = [command for command in commands if not command.future.done()]
        if commands:
            task = asyncio.create_task(self._flush(commands), name="redis-script-batch")
            self.tasks.add(task)
            task.add_done_callback(self._completed)
        elif self.pending:
            self.scheduled = asyncio.get_running_loop().call_soon(self._launch)

    def _completed(self, task: asyncio.Task[None]) -> None:
        self.tasks.discard(task)
        if self.pending and not self.closed and self.scheduled is None:
            self.scheduled = asyncio.get_running_loop().call_soon(self._launch)

    async def _flush(self, commands: list[Command]) -> None:
        try:
            # transaction=False: each Lua call is atomic independently. No MULTI/EXEC,
            # cross-tenant transaction, timer delay, or read-modify-write round trip.
            results = await asyncio.get_running_loop().run_in_executor(
                self.executor, self._send, commands
            )
            for command, result in zip(commands, results, strict=True):
                if not command.future.done():
                    if isinstance(result, Exception):
                        command.future.set_exception(result)
                    else:
                        command.future.set_result(result)
        except asyncio.CancelledError:
            for command in commands:
                if not command.future.done():
                    command.future.set_exception(RedisError("Script batch interrupted"))
            raise
        except Exception as error:
            for command in commands:
                if not command.future.done():
                    command.future.set_exception(error)

    def _send(self, commands: list[Command]) -> list[Any]:
        with self.client.pipeline(transaction=False) as pipeline:
            for command in commands:
                if command.raw is not None:
                    raw_pipeline: Any = pipeline
                    raw_pipeline.execute_command(*command.raw)
                else:
                    pipeline.evalsha(
                        command.sha, len(command.keys), *command.keys, *map(str, command.args)
                    )
            return list(pipeline.execute(raise_on_error=False))

    async def close(self) -> None:
        self.closed = True
        if self.scheduled is not None:
            self.scheduled.cancel()
            self.scheduled = None
        while self.pending:
            command = self.pending.popleft()
            if not command.future.done():
                command.future.set_exception(RedisError("Script batch closed"))
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await asyncio.to_thread(self.executor.shutdown, wait=True, cancel_futures=True)
        await asyncio.to_thread(self.resolver.shutdown, wait=True, cancel_futures=True)
        await asyncio.to_thread(self.client.close)
        await asyncio.to_thread(self.pool.disconnect)
