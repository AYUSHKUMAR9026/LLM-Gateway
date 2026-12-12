import asyncio
import hashlib
import random
import re
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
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
from app.registry.models import MockScript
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


def valid_script(value: str) -> bool:
    return (
        value in FAILURES
        or re.fullmatch(
            r"(?:rate_limit|unavailable|timeout)_then_success_\d+|retry_after_\d+|slow_first_\d+|stall_\d+_\d+",
            value,
        )
        is not None
    )


class ChunkMetadata(TypedDict):
    id: str
    model: str
    created: int


class MockProvider(LLMProvider):
    def __init__(
        self,
        latency_ms: float = 0,
        *,
        script: MockScript | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.delay = latency_ms / 1000
        self.script, self.clock, self.sleep = script, clock, sleep or asyncio.sleep
        self.rng = random.Random(script.seed if script else 0)
        self.requests = 0
        self.incident_started: float | None = None

    async def scripted(self) -> int:
        script = self.script
        if script is None:
            return 0
        self.requests += 1
        sequence = self.requests
        await self.sleep((script.latency_ms + self.rng.uniform(0, script.random_latency_ms)) / 1000)
        if script.healthy_requests is not None and sequence > script.healthy_requests:
            if self.incident_started is None:
                self.incident_started = self.clock()
            if self.clock() - self.incident_started < script.unavailable_seconds:
                raise ProviderUnavailable()
        if script.retry_after is not None:
            raise ProviderRateLimited(429, script.retry_after)
        if self.rng.random() < script.failure_probability:
            raise ProviderUnavailable()
        return sequence

    def check_failure(self, request: ProviderRequest, *, streaming: bool) -> None:
        suffix = request.upstream_model.partition(":")[2]
        failure = request.mock_failure or (suffix if valid_script(suffix) else None)
        if failure == "malformed_stream" and streaming:
            return
        if failure and not valid_script(failure):
            raise ProviderBadRequest()
        if failure and "_then_success_" in failure:
            kind, _, count = failure.partition("_then_success_")
            if request.attempt_number <= int(count):
                raise FAILURES.get(kind, ProviderBadRequest)()
            return
        if failure and failure.startswith(("slow_first_", "stall_")):
            return
        if failure and failure.startswith("retry_after_"):
            raise ProviderRateLimited(429, float(failure.removeprefix("retry_after_")))
        if failure:
            raise FAILURES.get(failure, ProviderBadRequest)()

    def response(self, request: ProviderRequest, sequence: int | None = None) -> NormalizedResponse:
        last_user = next((m.text for m in reversed(request.chat.messages) if m.role == "user"), "")
        text = "Mock response: " + last_user
        if self.script and self.script.outputs:
            index = self.requests if sequence is None else sequence
            text = self.script.outputs[min(max(0, index - 1), len(self.script.outputs) - 1)]
        stops = request.chat.stop or []
        if isinstance(stops, str):
            stops = [stops]
        for stop in stops:
            text = text.split(stop, 1)[0] if stop else text
        finish: FinishReason = self.script.finish_reason if self.script else "stop"
        if request.chat.max_tokens and len(text.split()) > request.chat.max_tokens:
            text = " ".join(text.split()[: request.chat.max_tokens])
            finish = "length"
        prompt = sum(len(m.text.split()) for m in request.chat.messages)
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
        await self.sleep(self.delay)
        sequence = await self.scripted()
        self.check_failure(request, streaming=False)
        return self.response(request, sequence)

    async def stream(self, request: ProviderRequest) -> AsyncGenerator[NormalizedChunk, None]:
        failure = request.mock_failure or request.upstream_model.partition(":")[2]
        if failure.startswith("slow_first_"):
            await self.sleep(float(failure.removeprefix("slow_first_")) / 1000)
        await self.sleep(self.delay)
        sequence = await self.scripted()
        self.check_failure(request, streaming=True)
        response = self.response(request, sequence)
        common: ChunkMetadata = {
            "id": response.id,
            "model": response.model,
            "created": response.created,
        }
        yield NormalizedChunk(**common, choices=[ChunkChoice(delta=Delta(role="assistant"))])
        if failure == "malformed_stream":
            raise ProviderError()
        words = (response.choices[0].message.content or "").split(" ")
        for index, word in enumerate(words):
            if failure.startswith("stall_"):
                _, count, delay = failure.split("_")
                if index + 1 == int(count):
                    await self.sleep(float(delay) / 1000)
            await self.sleep(self.delay)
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
