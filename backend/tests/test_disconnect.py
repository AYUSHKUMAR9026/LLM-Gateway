import asyncio
import json
from collections.abc import AsyncIterator

import httpx
import pytest
import respx
from conftest import TEST_KEY
from pydantic import SecretStr
from sqlalchemy import select
from starlette.types import Message, Scope

from app.core.config import Settings
from app.db.models import RequestLog
from app.main import create_app


class BlockingUpstream(httpx.AsyncByteStream):
    def __init__(self, *, block_before_first: bool) -> None:
        self.block_before_first = block_before_first
        self.started = asyncio.Event()
        self.closed = False
        self.cancelled = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.started.set()
        try:
            if not self.block_before_first:
                chunk = {
                    "id": "test",
                    "model": "gpt-4o-mini",
                    "choices": [
                        {"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}
                    ],
                }
                yield f"data: {json.dumps(chunk)}\n\n".encode()
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.parametrize("before_first", [False, True])
@pytest.mark.parametrize("spec_version", ["2.0", "2.4"])
@respx.mock
async def test_disconnect_cancels_upstream(
    settings: Settings, before_first: bool, spec_version: str
) -> None:
    settings.openai_api_key = SecretStr("test-upstream-key")
    upstream = BlockingUpstream(block_before_first=before_first)
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, stream=upstream)
    )
    app = create_app(settings)
    incoming: asyncio.Queue[Message] = asyncio.Queue()
    await incoming.put(
        {
            "type": "http.request",
            "body": json.dumps(
                {
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": "Hi"}],
                    "stream": True,
                }
            ).encode(),
            "more_body": False,
        }
    )
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": spec_version},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "server": ("test", 80),
        "client": ("test", 1),
        "headers": [
            (b"authorization", ("Bearer " + TEST_KEY).encode()),
            (b"content-type", b"application/json"),
        ],
    }
    delivered = False

    async def send(message: Message) -> None:
        nonlocal delivered
        if message["type"] == "http.response.body" and not delivered and not before_first:
            delivered = True
            await incoming.put({"type": "http.disconnect"})

    async with app.router.lifespan_context(app):
        task = asyncio.create_task(app(scope, incoming.get, send))
        try:
            await asyncio.wait_for(upstream.started.wait(), timeout=5)
            if before_first:
                await incoming.put({"type": "http.disconnect"})
            await asyncio.wait_for(task, timeout=5)
            await app.state.usage_logger.flush()
            async with app.state.database.sessions() as session:
                rows = list(await session.scalars(select(RequestLog)))
            assert len(rows) == 1
            assert rows[0].status == "error"
            assert rows[0].error_type == "client_disconnected"
            assert rows[0].http_status == (499 if before_first else 200)
            deployment = await app.state.gateway.health.snapshot("gpt-4o-mini")
            assert deployment["in_flight"] == deployment["probes"] == 0
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert upstream.closed
    assert upstream.cancelled
    assert delivered == (not before_first)
