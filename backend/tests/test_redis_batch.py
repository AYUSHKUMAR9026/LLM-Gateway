import asyncio
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from redis.asyncio import Redis
from redis.exceptions import NoScriptError, RedisError

from app.services.redis_batch import ScriptBatcher
from app.services.redis_connection import DeadlineConnection, DeadlineSSLConnection


async def test_batch_results_errors_and_transport_failure() -> None:
    client: Redis = Redis()
    batcher = ScriptBatcher(client, 0.025)
    try:
        assert batcher.pool.connection_kwargs["socket_timeout"] == 0.025
        assert batcher.pool.connection_kwargs["socket_connect_timeout"] == 0.025
        assert batcher.pool.max_connections == 1
        with patch.object(batcher, "_send", return_value=["ok", NoScriptError()]):
            results = await asyncio.gather(
                batcher.execute("sha", [], []),
                batcher.execute("sha", [], []),
                return_exceptions=True,
            )
        assert results[0] == "ok" and isinstance(results[1], NoScriptError)
        with patch.object(batcher, "_send", side_effect=RedisError("unavailable")):
            with pytest.raises(RedisError, match="unavailable"):
                await batcher.execute("sha", [], [])
    finally:
        await batcher.close()
        await client.aclose()


async def test_batch_shutdown_completes_queued_and_inflight_waiters() -> None:
    client: Redis = Redis()
    batcher = ScriptBatcher(client, 0.025)
    queued = asyncio.create_task(batcher.execute("sha", [], []))
    await asyncio.sleep(0)
    await batcher.close()
    with pytest.raises(RedisError, match="closed"):
        await queued
    with pytest.raises(RedisError, match="closed"):
        await batcher.execute("sha", [], [])
    await client.aclose()

    client = Redis()
    batcher = ScriptBatcher(client, 0.025)
    entered, release = threading.Event(), threading.Event()

    def blocked_send(commands: object) -> list[str]:
        entered.set()
        release.wait(1)
        return ["ok"]

    try:
        with patch.object(batcher, "_send", side_effect=blocked_send):
            pending = asyncio.create_task(batcher.execute("sha", [], []))
            await asyncio.to_thread(entered.wait, 1)
            release.set()
            await batcher.close()
            with pytest.raises(RedisError, match="interrupted"):
                await pending
    finally:
        await client.aclose()


async def test_cancelled_waiter_does_not_cancel_shared_batch() -> None:
    client: Redis = Redis()
    batcher = ScriptBatcher(client, 0.025)
    try:
        with patch.object(batcher, "_send", return_value=["ok"]):
            cancelled = asyncio.create_task(batcher.execute("sha", [], []))
            healthy = asyncio.create_task(batcher.execute("sha", [], []))
            await asyncio.sleep(0)
            cancelled.cancel()
            results = await asyncio.gather(cancelled, healthy, return_exceptions=True)
            assert isinstance(results[0], asyncio.CancelledError)
            assert results[1] == "ok"
    finally:
        await batcher.close()
        await client.aclose()


async def test_dns_lookup_obeys_default_connect_deadline() -> None:
    resolver = ThreadPoolExecutor(max_workers=1)
    release = threading.Event()
    connection = DeadlineConnection(resolver=resolver, host="redis", socket_connect_timeout=0.025)

    def stalled(*args: object) -> list[object]:
        release.wait(1)
        return []

    try:
        with patch("socket.getaddrinfo", new=stalled):
            before = time.perf_counter()
            with pytest.raises(TimeoutError):
                await asyncio.to_thread(connection._connect)
            assert time.perf_counter() - before < 0.2
    finally:
        release.set()
        resolver.shutdown()


async def test_completed_io_survives_delayed_loop_notification() -> None:
    client: Redis = Redis()
    batcher = ScriptBatcher(client, 0.025)
    loop = asyncio.get_running_loop()

    try:
        completed = threading.Event()

        def send(commands: object) -> list[str]:
            completed.set()
            return ["ok"]

        with patch.object(batcher, "_send", new=send):
            pending = loop.create_task(batcher.execute("sha", [], []))
            assert await asyncio.to_thread(completed.wait, 1)
            time.sleep(0.05)  # noqa: ASYNC251 - deliberately delay the I/O notification.
            assert await pending == "ok"
    finally:
        await batcher.close()
        await client.aclose()


def test_connection_resolution_empty_and_connect_failure() -> None:
    resolver = ThreadPoolExecutor(max_workers=1)
    connection = DeadlineConnection(
        resolver=resolver, socket_keepalive=True, socket_keepalive_options={socket.TCP_KEEPIDLE: 1}
    )
    try:
        with patch("socket.getaddrinfo", return_value=[]):
            with pytest.raises(OSError, match="no addresses"):
                connection._connect()
        address = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 9))]
        with patch("socket.getaddrinfo", return_value=address), patch("socket.socket") as create:
            create.return_value.connect.side_effect = OSError("refused")
            with pytest.raises(OSError, match="refused"):
                connection._connect()
            create.return_value.close.assert_called_once()
    finally:
        resolver.shutdown()


@pytest.mark.parametrize("url", ["rediss://example.test:6379/0", "unix:///tmp/redis.sock"])
async def test_transport_preserves_tls_and_unix_urls(url: str) -> None:
    client: Redis = Redis.from_url(url)
    batcher = ScriptBatcher(client, 0.025)
    try:
        if url.startswith("rediss:"):
            assert batcher.pool.connection_class is DeadlineSSLConnection
            assert batcher.pool.connection_kwargs["host"] == "example.test"
        else:
            assert batcher.pool.connection_kwargs["path"] == "/tmp/redis.sock"
    finally:
        await batcher.close()
        await client.aclose()


async def test_cancelled_cohort_does_not_starve_next_batch() -> None:
    client: Redis = Redis()
    batcher = ScriptBatcher(client, 0.025)
    try:
        with patch.object(batcher, "_send", return_value=["ok"] * 6):
            pending = [asyncio.create_task(batcher.execute("sha", [], [])) for _ in range(70)]
            await asyncio.sleep(0)
            for task in pending[:64]:
                task.cancel()
            results = await asyncio.gather(*pending, return_exceptions=True)
            assert all(isinstance(r, asyncio.CancelledError) for r in results[:64])
            assert results[64:] == ["ok"] * 6
    finally:
        await batcher.close()
        await client.aclose()
