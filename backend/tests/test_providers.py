import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from app.core.config import Settings
from app.providers.base import ProviderRequest
from app.providers.compatible import (
    ERROR_BODY_LIMIT,
    CompatibleProvider,
    attach_upstream_diagnostics,
    classify_error,
    parse_error_details,
    read_error_details,
)
from app.providers.errors import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderBillingError,
    ProviderConnectionError,
    ProviderError,
    ProviderModelUnavailable,
    ProviderQuotaExceeded,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
)
from app.providers.gemini import GeminiProvider
from app.providers.groq import GroqProvider
from app.providers.mock import FAILURES, MockProvider
from app.providers.openai import OpenAIProvider
from app.providers.registry import build_providers
from app.schemas.chat import ChatRequest, Message

ADAPTERS = [OpenAIProvider, GroqProvider, GeminiProvider]
URL = "https://provider.test/v1/chat/completions"


@pytest.fixture
def provider_request() -> ProviderRequest:
    return ProviderRequest(
        ChatRequest(
            model="alias",
            messages=[
                Message(role="system", content="Be concise"),
                Message(role="developer", content="Be kind"),
                Message(role="user", content="Hello"),
            ],
        ),
        "upstream",
    )


def completion() -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "created": 1,
        "model": "upstream",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "Hello"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 4, "completion_tokens": 1, "total_tokens": 5},
    }


def chunk(*, finish: str | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-test",
        "created": 1,
        "model": "upstream",
        "choices": [
            {
                "index": 0,
                "delta": {"content": "Hello" if finish is None else ""},
                "finish_reason": finish,
            }
        ],
    }


def adapter(cls: type[CompatibleProvider], client: httpx.AsyncClient) -> CompatibleProvider:
    return cls(client, "test-secret", "https://provider.test/v1", 2, 10)


@pytest.mark.parametrize("cls", ADAPTERS)
@respx.mock
async def test_complete(cls: type[CompatibleProvider], provider_request: ProviderRequest) -> None:
    route = respx.post(URL).mock(return_value=httpx.Response(200, json=completion()))
    async with httpx.AsyncClient(verify=False) as client:
        result = await adapter(cls, client).complete(provider_request)
    assert result.usage.total_tokens == 5
    payload = json.loads(route.calls[0].request.content)
    assert payload["model"] == "upstream"
    assert payload["messages"][0]["role"] == "system"
    assert payload["messages"][1]["role"] == ("system" if cls is GeminiProvider else "developer")
    assert route.calls[0].request.headers["authorization"] == "Bearer test-secret"


@pytest.mark.parametrize("cls", ADAPTERS)
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "status,error",
    [
        (400, ProviderBadRequest),
        (401, ProviderAuthError),
        (402, ProviderBillingError),
        (403, ProviderAuthError),
        (404, ProviderModelUnavailable),
        (408, ProviderTimeout),
        (429, ProviderRateLimited),
        (498, ProviderUnavailable),
        (500, ProviderUnavailable),
        (503, ProviderUnavailable),
        (504, ProviderTimeout),
    ],
)
@respx.mock
async def test_status_errors(
    cls: type[CompatibleProvider],
    stream: bool,
    status: int,
    error: type[ProviderError],
    provider_request: ProviderRequest,
) -> None:
    respx.post(URL).mock(
        return_value=httpx.Response(status, json={"error": "secret upstream text"})
    )
    async with httpx.AsyncClient(verify=False) as client:
        with pytest.raises(error) as info:
            provider = adapter(cls, client)
            if stream:
                _ = [item async for item in provider.stream(provider_request)]
            else:
                await provider.complete(provider_request)
    assert info.value.upstream_status_code == status
    assert "secret" not in str(info.value)


@pytest.mark.parametrize("cls", ADAPTERS)
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "failure,expected",
    [
        (httpx.ReadTimeout("secret"), ProviderTimeout),
        (httpx.ConnectError("secret"), ProviderConnectionError),
    ],
)
@respx.mock
async def test_transport_errors(
    cls: type[CompatibleProvider],
    stream: bool,
    failure: Exception,
    expected: type[ProviderError],
    provider_request: ProviderRequest,
) -> None:
    respx.post(URL).mock(side_effect=failure)
    async with httpx.AsyncClient(verify=False) as client:
        with pytest.raises(expected) as info:
            provider = adapter(cls, client)
            if stream:
                _ = [item async for item in provider.stream(provider_request)]
            else:
                await provider.complete(provider_request)
    assert info.value.upstream_status_code is None


@pytest.mark.parametrize("cls", [GeminiProvider, GroqProvider])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "status,code,expected",
    [
        (429, "insufficient_quota", ProviderQuotaExceeded),
        (403, "model_permission_blocked_project", ProviderModelUnavailable),
        (400, "model_decommissioned", ProviderModelUnavailable),
    ],
)
@respx.mock
async def test_safe_provider_error_classification(
    cls: type[CompatibleProvider],
    stream: bool,
    status: int,
    code: str,
    expected: type[ProviderError],
    provider_request: ProviderRequest,
) -> None:
    respx.post(URL).mock(
        return_value=httpx.Response(
            status, json={"error": {"code": code, "message": "secret upstream data"}}
        )
    )
    async with httpx.AsyncClient() as client:
        provider = adapter(cls, client)
        with pytest.raises(expected) as info:
            if stream:
                _ = [item async for item in provider.stream(provider_request)]
            else:
                await provider.complete(provider_request)
    assert info.value.upstream_status_code == status
    assert "secret" not in str(info.value)
    assert not info.value.is_retryable


@pytest.mark.parametrize("cls", [GeminiProvider, GroqProvider])
@respx.mock
async def test_stream_error_event_preserves_actual_http_status(
    cls: type[CompatibleProvider], provider_request: ProviderRequest
) -> None:
    respx.post(URL).mock(
        return_value=httpx.Response(
            200, text='data: {"error":{"code":"quota_exceeded","message":"secret"}}\n\n'
        )
    )
    async with httpx.AsyncClient() as client:
        with pytest.raises(ProviderQuotaExceeded) as info:
            _ = [item async for item in adapter(cls, client).stream(provider_request)]
    assert info.value.upstream_status_code == 200
    assert "secret" not in str(info.value)


@pytest.mark.parametrize("stream", [False, True])
@respx.mock
async def test_503_diagnostics_are_bounded_and_sanitized(
    stream: bool, provider_request: ProviderRequest
) -> None:
    respx.post(URL).mock(
        return_value=httpx.Response(
            503,
            headers={"Retry-After": "12"},
            json={
                "error": {
                    "code": 503,
                    "status": "UNAVAILABLE",
                    "message": "The model is overloaded. private-secret",
                }
            },
        )
    )
    async with httpx.AsyncClient() as client:
        with pytest.raises(ProviderUnavailable) as info:
            provider = adapter(GeminiProvider, client)
            if stream:
                _ = [item async for item in provider.stream(provider_request)]
            else:
                await provider.complete(provider_request)
    assert info.value.upstream_status_code == 503
    assert info.value.upstream_error_code == "UNAVAILABLE"
    assert (
        info.value.upstream_error_summary == "Provider reports overload or insufficient capacity."
    )
    assert info.value.retry_after == 12
    assert "private-secret" not in str(info.value.__dict__)


@pytest.mark.parametrize(
    "cls,model,supports_reasoning",
    [
        (GeminiProvider, "gemini-3.8-flash", True),
        (GeminiProvider, "gemini-2.5-flash", False),
        (GroqProvider, "openai/gpt-oss-120b", True),
        (GroqProvider, "llama-3.3-70b-versatile", False),
        (OpenAIProvider, "gpt-4o-mini", False),
    ],
)
async def test_reasoning_effort_only_sent_to_supported_models(
    cls: type[CompatibleProvider],
    model: str,
    supports_reasoning: bool,
    provider_request: ProviderRequest,
) -> None:
    chat = provider_request.chat.model_copy(update={"reasoning_effort": "low"})
    async with httpx.AsyncClient() as client:
        provider = adapter(cls, client)
        for stream in (False, True):
            payload = provider.payload(ProviderRequest(chat, model), stream=stream)
            assert payload.get("reasoning_effort") == ("low" if supports_reasoning else None)


@pytest.mark.parametrize("cls", ADAPTERS)
@respx.mock
async def test_stream(cls: type[CompatibleProvider], provider_request: ProviderRequest) -> None:
    usage = completion()["usage"]
    usage_chunk = {**chunk(), "choices": [], "x_groq": {"usage": usage}}
    events = [chunk(), chunk(finish="stop"), usage_chunk]
    body = (
        ": heartbeat\r\nevent: message\r\n"
        + "".join(f"data: {json.dumps(event)}\r\n\r\n" for event in events)
        + "data: [DONE]"
    )
    route = respx.post(URL).mock(return_value=httpx.Response(200, text=body))
    async with httpx.AsyncClient(verify=False) as client:
        chunks = [item async for item in adapter(cls, client).stream(provider_request)]
    assert chunks[0].choices[0].delta.content == "Hello"
    assert chunks[1].choices[0].finish_reason == "stop"
    assert chunks[2].usage is not None and chunks[2].usage.total_tokens == 5
    assert json.loads(route.calls[0].request.content)["stream_options"]["include_usage"]


@pytest.mark.parametrize(
    "body",
    [
        "data: not-json\n\n",
        "data: {}\n\n",
        "data: [DONE]\n\n",
        "garbage\n\n",
        f"data: {json.dumps(chunk())}\n\n",
        "data: []\n\n",
        'data: {"error":{"message":"secret"}}\n\n',
        'data: {"error":{"code":429}}\n\n',
    ],
)
@respx.mock
async def test_malformed_stream(body: str, provider_request: ProviderRequest) -> None:
    respx.post(URL).mock(return_value=httpx.Response(200, text=body))
    async with httpx.AsyncClient(verify=False) as client:
        with pytest.raises(ProviderError):
            _ = [item async for item in adapter(OpenAIProvider, client).stream(provider_request)]


@pytest.mark.parametrize("body", ["not json", "{}", "[]", '{"error": "secret"}'])
@respx.mock
async def test_malformed_response(body: str, provider_request: ProviderRequest) -> None:
    respx.post(URL).mock(return_value=httpx.Response(200, text=body))
    async with httpx.AsyncClient(verify=False) as client:
        with pytest.raises(ProviderError):
            await adapter(OpenAIProvider, client).complete(provider_request)


@pytest.mark.parametrize("cls", ADAPTERS)
@pytest.mark.parametrize("finish", ["stop", "length", "content_filter"])
@respx.mock
async def test_finish_reasons(
    cls: type[CompatibleProvider], finish: str, provider_request: ProviderRequest
) -> None:
    data = completion()
    data["choices"][0]["finish_reason"] = finish
    if finish == "content_filter":
        data["choices"][0]["message"]["content"] = None
    respx.post(URL).mock(return_value=httpx.Response(200, json=data))
    async with httpx.AsyncClient(verify=False) as client:
        result = await adapter(cls, client).complete(provider_request)
    assert result.choices[0].finish_reason == finish


class TrackedStream(httpx.AsyncByteStream):
    def __init__(self) -> None:
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield f"data: {json.dumps(chunk())}\n\n".encode()
        yield f"data: {json.dumps(chunk(finish='stop'))}\n\ndata: [DONE]\n\n".encode()

    async def aclose(self) -> None:
        self.closed = True


@respx.mock
async def test_close_upstream_on_generator_close(provider_request: ProviderRequest) -> None:
    upstream = TrackedStream()
    respx.post(URL).mock(return_value=httpx.Response(200, stream=upstream))
    async with httpx.AsyncClient(verify=False) as client:
        iterator = adapter(OpenAIProvider, client).stream(provider_request)
        await anext(iterator)
        await iterator.aclose()
    assert upstream.closed


async def test_mock(provider_request: ProviderRequest) -> None:
    provider = MockProvider()
    result = await provider.complete(provider_request)
    assert result.choices[0].message.content == "Mock response: Hello"
    assert result.id == (await provider.complete(provider_request)).id
    chunks = [item async for item in provider.stream(provider_request)]
    assert "".join(c.choices[0].delta.content or "" for c in chunks if c.choices) == (
        result.choices[0].message.content
    )
    assert chunks[-1].usage == result.usage
    for failure, error in FAILURES.items():
        request = ProviderRequest(provider_request.chat, "echo", failure)
        with pytest.raises(error):
            await provider.complete(request)
        with pytest.raises(error):
            _ = [item async for item in provider.stream(request)]


async def test_mock_parameters(provider_request: ProviderRequest) -> None:
    chat = provider_request.chat.model_copy(update={"max_tokens": 1})
    result = await MockProvider().complete(ProviderRequest(chat, "echo"))
    assert result.choices[0].finish_reason == "length"
    for stop in ("Hello", ["Hello"]):
        chat = provider_request.chat.model_copy(update={"stop": stop})
        result = await MockProvider().complete(ProviderRequest(chat, "echo"))
        assert result.choices[0].message.content == "Mock response: "


async def test_provider_registry() -> None:
    async with httpx.AsyncClient(verify=False) as client:
        settings = Settings(openai_api_key=SecretStr(""), groq_api_key=None, gemini_api_key=None)
        assert list(build_providers(settings, client)) == ["mock"]
        settings = Settings(
            openai_api_key=SecretStr("a"),
            groq_api_key=SecretStr("b"),
            gemini_api_key=SecretStr("c"),
        )
        assert set(build_providers(settings, client)) == {"mock", "openai", "groq", "gemini"}


@pytest.mark.parametrize(
    "code,expected",
    [
        ("payment_required", ProviderBillingError),
        ("rate_limit_exceeded", ProviderRateLimited),
        ("authentication", ProviderAuthError),
        ("deadline_exceeded", ProviderTimeout),
    ],
)
def test_machine_readable_provider_error_codes(code: str, expected: type[ProviderError]) -> None:
    assert isinstance(classify_error(400, {"code": code}), expected)


@pytest.mark.parametrize(
    "message,expected",
    [
        ("temporarily unavailable private-credential", "Provider reports service unavailability."),
        ("quota private-credential", "Provider reports a quota or rate limit."),
        ("billing private-credential", "Provider reports an account billing condition."),
    ],
)
def test_provider_diagnostics_omit_raw_error_message(message: str, expected: str) -> None:
    error = ProviderError()
    attach_upstream_diagnostics(error, {"message": message})
    assert error.upstream_error_summary == expected


async def test_provider_error_body_is_bounded() -> None:
    oversized = b"x" * (ERROR_BODY_LIMIT + 1)
    assert parse_error_details(oversized) == {}
    assert await read_error_details(httpx.Response(503, content=oversized)) == {}

    class BrokenBody(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"{"
            raise httpx.ReadError("connection ended")

    assert await read_error_details(httpx.Response(503, stream=BrokenBody())) == {}
