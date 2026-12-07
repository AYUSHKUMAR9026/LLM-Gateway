import json
import time
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

import httpx
from pydantic import ValidationError

from app.providers.base import LLMProvider, ProviderRequest
from app.providers.errors import (
    ProviderContextWindowExceeded,
    ProviderError,
    ProviderTimeout,
    ProviderUnavailable,
    from_status,
    parse_retry_after,
)
from app.schemas.chat import NormalizedChunk, NormalizedResponse


class CompatibleProvider(LLMProvider):
    """Transport for providers with an OpenAI-compatible Chat Completions API."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        api_key: str,
        base_url: str,
        connect_timeout: float,
        read_timeout: float,
    ) -> None:
        self.client = client
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.timeout = httpx.Timeout(read_timeout, connect=connect_timeout, pool=connect_timeout)

    def payload(self, request: ProviderRequest, *, stream: bool) -> dict[str, Any]:
        payload = request.chat.model_dump(exclude_none=True)
        payload.update(model=request.upstream_model, stream=stream)
        if stream:
            payload["stream_options"] = {"include_usage": True}
        return payload

    def normalize(self, data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ProviderError()
        if "error" in data:
            error = data["error"]
            status = error.get("code") if isinstance(error, dict) else None
            if isinstance(status, int) and 400 <= status <= 599:
                raise from_status(status)
            raise ProviderError()
        # Groq can report usage in an extension, especially in streamed responses.
        if not data.get("usage") and isinstance(data.get("x_groq"), dict):
            data["usage"] = data["x_groq"].get("usage")
        return data

    def response_error(self, response: httpx.Response) -> ProviderError:
        error = from_status(response.status_code)
        if response.status_code == 400:
            try:
                body = response.json()
                details = body.get("error", {}) if isinstance(body, dict) else {}
                if isinstance(details, dict) and details.get("code") in (
                    "context_length_exceeded",
                    "context_window_exceeded",
                ):
                    return ProviderContextWindowExceeded(400)
            except ValueError:
                pass
        if response.status_code in (429, 503):
            error.retry_after = parse_retry_after(response.headers.get("retry-after"), time.time())
        return error

    async def complete(self, request: ProviderRequest) -> NormalizedResponse:
        try:
            response = await self.client.post(
                self.url,
                headers=self.headers,
                json=self.payload(request, stream=False),
                timeout=self.timeout,
            )
            if not response.is_success:
                raise self.response_error(response)
            return NormalizedResponse.model_validate(self.normalize(response.json()))
        except httpx.TimeoutException as exc:
            raise ProviderTimeout() from exc
        except httpx.RequestError as exc:
            raise ProviderUnavailable() from exc
        except (ValueError, ValidationError) as exc:
            raise ProviderError() from exc

    async def stream(self, request: ProviderRequest) -> AsyncGenerator[NormalizedChunk, None]:
        try:
            async with self.client.stream(
                "POST",
                self.url,
                headers=self.headers,
                json=self.payload(request, stream=True),
                timeout=self.timeout,
            ) as response:
                if not response.is_success:
                    if response.status_code == 400:
                        await response.aread()
                    raise self.response_error(response)
                finished = False
                async for event in sse_data(response):
                    if event == "[DONE]":
                        if not finished:
                            raise ProviderError()
                        return
                    chunk = NormalizedChunk.model_validate(self.normalize(json.loads(event)))
                    finished = finished or any(c.finish_reason is not None for c in chunk.choices)
                    yield chunk
                # Silent truncation is an upstream protocol failure, not a successful completion.
                raise ProviderError()
        except httpx.TimeoutException as exc:
            raise ProviderTimeout() from exc
        except httpx.RequestError as exc:
            raise ProviderUnavailable() from exc
        except (ValueError, ValidationError) as exc:
            raise ProviderError() from exc


async def sse_data(response: httpx.Response) -> AsyncIterator[str]:
    """Parse SSE frames, including CRLF, comments and multiline data fields."""
    data: list[str] = []
    async for line in response.aiter_lines():
        if not line:
            if data:
                yield "\n".join(data)
                data.clear()
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line.startswith((":", "event:", "id:", "retry:")):
            raise ProviderError()
    if data:
        yield "\n".join(data)
