import asyncio
from collections.abc import AsyncGenerator, Awaitable
from typing import cast
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import Response
from starlette.types import Message, Scope
from test_api import BODY
from test_logging import logs
from test_tenants import app_of

from app.api.chat import GatewayStreamingResponse, first_chunk
from app.core.body_limit import BodyLimitMiddleware
from app.core.config import Settings
from app.core.errors import GatewayError
from app.main import create_app
from app.providers.base import ProviderRequest
from app.providers.errors import ProviderError
from app.providers.mock import MockProvider
from app.schemas.chat import NormalizedChunk


async def empty() -> AsyncGenerator[NormalizedChunk, None]:
    chunk: NormalizedChunk
    for chunk in ():
        yield chunk


async def test_first_chunk_edge_cases() -> None:
    scope: Scope = {"type": "http", "headers": []}
    queue: asyncio.Queue[Message] = asyncio.Queue()
    with pytest.raises(ProviderError):
        await first_chunk(Request(scope, queue.get), empty())

    async def blocked() -> AsyncGenerator[NormalizedChunk, None]:
        await asyncio.Event().wait()
        chunk: NormalizedChunk
        for chunk in ():
            yield chunk

    await queue.put({"type": "http.request", "body": b"", "more_body": False})
    await queue.put({"type": "http.disconnect"})
    with pytest.raises(GatewayError, match="disconnected"):
        await first_chunk(Request(scope, queue.get), blocked())


async def test_closed_socket_and_background_cleanup() -> None:
    async def events() -> AsyncGenerator[str, None]:
        yield "data: test\n\n"

    async def receive() -> Message:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body":
            raise OSError("socket closed")

    response = GatewayStreamingResponse(events(), empty())
    complete = AsyncMock()
    response.background = BackgroundTask(complete)
    await response({"type": "http"}, receive, send)
    complete.assert_awaited_once()


class EmptyProvider(MockProvider):
    async def stream(self, request: ProviderRequest) -> AsyncGenerator[NormalizedChunk, None]:
        chunk: NormalizedChunk
        for chunk in ():
            yield chunk


def test_empty_upstream_is_logged_as_error(client: TestClient, auth: dict[str, str]) -> None:
    app_of(client).state.gateway.providers["mock"] = EmptyProvider()
    assert (
        client.post("/v1/chat/completions", json={**BODY, "stream": True}, headers=auth).status_code
        == 502
    )
    (row,) = logs(client)
    assert row.status == "error" and row.error_type == "provider_error"


async def test_fallback_exception_handler() -> None:
    app = create_app()
    response = await cast(
        Awaitable[Response],
        app.exception_handlers[Exception](
            Request({"type": "http", "headers": [], "state": {"request_id": "test"}}),
            RuntimeError("sensitive details"),
        ),
    )
    assert response.status_code == 500
    assert b"sensitive" not in response.body


async def test_disconnect_while_reading_body() -> None:
    app = create_app()
    app.state.settings = Settings()
    inner = AsyncMock()
    receive = AsyncMock(return_value={"type": "http.disconnect"})
    await BodyLimitMiddleware(inner)(
        {"type": "http", "app": app, "headers": []}, receive, AsyncMock()
    )
    inner.assert_not_awaited()
