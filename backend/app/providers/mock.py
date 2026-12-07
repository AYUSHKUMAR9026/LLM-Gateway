import asyncio
import hashlib
from collections.abc import AsyncGenerator
from typing import TypedDict

from app.providers.base import LLMProvider, ProviderRequest
from app.providers.errors import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderError,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
)
from app.schemas.chat import (
    AssistantMessage,
    Choice,
    ChunkChoice,
    Delta,
    FinishReason,
    NormalizedChunk,
    NormalizedResponse,
    Usage,
)

FAILURES: dict[str, type[ProviderError]] = {
    "timeout": ProviderTimeout,
    "rate_limit": ProviderRateLimited,
    "unavailable": ProviderUnavailable,
    "bad_request": ProviderBadRequest,
    "auth_error": ProviderAuthError,
    "malformed_stream": ProviderError,
}


class ChunkMetadata(TypedDict):
    id: str
    model: str
    created: int


class MockProvider(LLMProvider):
    def __init__(self, latency_ms: float = 0) -> None:
        self.delay = latency_ms / 1000

    def check_failure(self, request: ProviderRequest, *, streaming: bool) -> None:
        failure = request.mock_failure
        if failure == "malformed_stream" and streaming:
            return
        if failure:
            raise FAILURES.get(failure, ProviderBadRequest)()

    def response(self, request: ProviderRequest) -> NormalizedResponse:
        last_user = next(
            (m.content for m in reversed(request.chat.messages) if m.role == "user"), ""
        )
        text = "Mock response: " + last_user
        stops = request.chat.stop or []
        if isinstance(stops, str):
            stops = [stops]
        for stop in stops:
            text = text.split(stop, 1)[0] if stop else text
        finish: FinishReason = "stop"
        if request.chat.max_tokens and len(text.split()) > request.chat.max_tokens:
            text = " ".join(text.split()[: request.chat.max_tokens])
            finish = "length"
        prompt = sum(len(m.content.split()) for m in request.chat.messages)
        completion = len(text.split())
        digest = hashlib.sha256(request.chat.model_dump_json().encode()).hexdigest()[:24]
        return NormalizedResponse(
            id=f"chatcmpl-mock-{digest}",
            model=request.upstream_model,
            choices=[Choice(message=AssistantMessage(content=text), finish_reason=finish)],
            usage=Usage(
                prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
            ),
        )

    async def complete(self, request: ProviderRequest) -> NormalizedResponse:
        await asyncio.sleep(self.delay)
        self.check_failure(request, streaming=False)
        return self.response(request)

    async def stream(self, request: ProviderRequest) -> AsyncGenerator[NormalizedChunk, None]:
        await asyncio.sleep(self.delay)
        self.check_failure(request, streaming=True)
        response = self.response(request)
        common: ChunkMetadata = {
            "id": response.id,
            "model": response.model,
            "created": response.created,
        }
        yield NormalizedChunk(**common, choices=[ChunkChoice(delta=Delta(role="assistant"))])
        if request.mock_failure == "malformed_stream":
            raise ProviderError()
        words = (response.choices[0].message.content or "").split(" ")
        for index, word in enumerate(words):
            await asyncio.sleep(self.delay)
            yield NormalizedChunk(
                **common,
                choices=[
                    ChunkChoice(delta=Delta(content=word + (" " if index < len(words) - 1 else "")))
                ],
            )
        yield NormalizedChunk(
            **common,
            choices=[ChunkChoice(delta=Delta(), finish_reason=response.choices[0].finish_reason)],
        )
        yield NormalizedChunk(**common, choices=[], usage=response.usage)
