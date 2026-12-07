import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import respx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request
from starlette.types import Message, Scope
from test_api import BODY
from test_execution_api import deterministic
from test_logging import logs
from test_tenants import app_of

from app.core.auth import authenticate
from app.core.body_limit import BodyLimitMiddleware
from app.core.config import Settings
from app.providers.base import ProviderRequest
from app.providers.errors import (
    ProviderBadRequest,
    ProviderContextWindowExceeded,
    ProviderError,
    ProviderUnavailable,
    RequestDeadlineExceeded,
)
from app.providers.mock import MockProvider
from app.providers.openai import OpenAIProvider
from app.registry.models import ModelRegistry
from app.schemas.chat import ChatRequest


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("code", [429, 503])
@respx.mock
async def test_upstream_retry_after_transport(stream: bool, code: int) -> None:
    respx.post("https://example.test/chat/completions").respond(code, headers={"Retry-After": "2"})
    async with httpx.AsyncClient() as client:
        provider = OpenAIProvider(client, "secret", "https://example.test", 1, 1)
        request = ProviderRequest(ChatRequest.model_validate(BODY), "example")
        with pytest.raises(ProviderError) as caught:
            if stream:
                _ = [chunk async for chunk in provider.stream(request)]
            else:
                await provider.complete(request)
        assert isinstance(caught.value, (ProviderUnavailable,)) or code == 429
        assert caught.value.retry_after == 2


@pytest.mark.parametrize(
    "body,context",
    [
        ({"error": {"code": "context_length_exceeded"}}, True),
        ({"error": {"code": "ordinary"}}, False),
        ([], False),
    ],
)
@respx.mock
async def test_context_error_transport(body: object, context: bool) -> None:
    respx.post("https://example.test/chat/completions").respond(400, json=body)
    async with httpx.AsyncClient() as client:
        provider = OpenAIProvider(client, "secret", "https://example.test", 1, 1)
        request = ProviderRequest(ChatRequest.model_validate(BODY), "example")
        with pytest.raises(ProviderBadRequest) as caught:
            await provider.complete(request)
        assert isinstance(caught.value, ProviderContextWindowExceeded) == context
        assert caught.value.upstream_status_code == 400


@respx.mock
async def test_non_json_bad_request_transport() -> None:
    respx.post("https://example.test/chat/completions").respond(400, text="secret")
    async with httpx.AsyncClient() as client:
        provider = OpenAIProvider(client, "secret", "https://example.test", 1, 1)
        with pytest.raises(ProviderBadRequest):
            await provider.complete(ProviderRequest(ChatRequest.model_validate(BODY), "example"))


@pytest.mark.parametrize("script", ["slow_first_50", "stall_1_50", "rate_limit_then_success_0"])
async def test_mock_scripts_without_waiting(script: str) -> None:
    request = ProviderRequest(ChatRequest.model_validate({**BODY, "stream": True}), "echo", script)
    with patch("app.providers.mock.asyncio.sleep", new=AsyncMock()) as sleep:
        chunks = [chunk async for chunk in MockProvider().stream(request)]
    assert chunks and chunks[-1].usage is not None
    if script != "rate_limit_then_success_0":
        assert any(call.args == (0.05,) for call in sleep.await_args_list)


@pytest.mark.parametrize("skip", ["disabled", "unconfigured", "context"])
def test_primary_skip_http(client: TestClient, auth: dict[str, str], skip: str) -> None:
    deterministic(client)
    registry = app_of(client).state.gateway.models
    primary = registry.models[-1]
    changes = (
        {"enabled": False}
        if skip == "disabled"
        else ({"provider": "openai"} if skip == "unconfigured" else {"context_window": 1})
    )
    registry.models[-1] = primary.model_copy(update=changes)
    result = client.post(
        "/v1/chat/completions", json={**BODY, "model": "mock-primary"}, headers=auth
    )
    assert result.status_code == 200
    assert result.headers["X-Gateway-Attempts"] == "1"
    assert result.headers["X-Gateway-Fallback-Used"] == "true"
    (row,) = logs(client)
    assert row.resolved_model == "mock-echo" and row.attempts == 1


def test_default_registry_chain() -> None:
    registry = ModelRegistry.load(Path("models.yaml"))
    assert [m.name for m in registry.chain(registry.resolve("mock-primary"))] == [
        "mock-primary",
        "mock-echo",
    ]


async def test_authentication_deadline() -> None:
    app = FastAPI()
    app.state.settings = Settings(request_deadline_seconds=0.01)

    async def blocked(token: str) -> None:
        await asyncio.Event().wait()

    app.state.authenticator = SimpleNamespace(authenticate=blocked)
    request = Request(
        {
            "type": "http",
            "path": "/v1/chat/completions",
            "headers": [],
            "app": app,
            "state": {"gateway_started_at": time.perf_counter()},
        }
    )
    with pytest.raises(RequestDeadlineExceeded):
        await authenticate(request)


async def test_body_read_deadline() -> None:
    app = FastAPI()
    app.state.settings = Settings(request_deadline_seconds=0.01)
    scope: Scope = {
        "type": "http",
        "path": "/v1/chat/completions",
        "headers": [],
        "app": app,
        "state": {"gateway_started_at": time.perf_counter()},
    }

    async def blocked() -> Message:
        await asyncio.Event().wait()
        return {"type": "http.disconnect"}

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    inner = AsyncMock()
    await BodyLimitMiddleware(inner)(scope, blocked, send)
    inner.assert_not_awaited()
    assert sent[0]["status"] == 504
    assert b"request_deadline_exceeded" in sent[1]["body"]
