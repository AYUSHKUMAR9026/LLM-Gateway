import json
import time
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any

import httpx
from pydantic import ValidationError

from app.providers.base import LLMProvider, ProviderRequest
from app.providers.errors import (
    ProviderAuthError,
    ProviderBillingError,
    ProviderConnectionError,
    ProviderContextWindowExceeded,
    ProviderError,
    ProviderModelUnavailable,
    ProviderQuotaExceeded,
    ProviderRateLimited,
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
            details = data["error"]
            status = details.get("code") if isinstance(details, dict) else None
            classified = classify_error(
                status if isinstance(status, int) and 400 <= status <= 599 else None, details
            )
            # An embedded error has a logical error code, while the HTTP response
            # was successful. The enclosing transport records the actual status.
            classified.upstream_status_code = None
            raise classified
        # Groq can report usage in an extension, especially in streamed responses.
        if not data.get("usage") and isinstance(data.get("x_groq"), dict):
            data["usage"] = data["x_groq"].get("usage")
        return data

    def response_error(self, response: httpx.Response) -> ProviderError:
        error = from_status(response.status_code)
        if response.status_code in (400, 403, 404, 429):
            try:
                body = response.json()
                details = body.get("error", {}) if isinstance(body, dict) else {}
                error = classify_error(response.status_code, details)
            except ValueError:
                pass
        if response.status_code in (429, 503):
            error.retry_after = parse_retry_after(response.headers.get("retry-after"), time.time())
        return error

    async def complete(self, request: ProviderRequest) -> NormalizedResponse:
        response: httpx.Response | None = None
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
        except ProviderError as exc:
            if response is not None and exc.upstream_status_code is None:
                exc.upstream_status_code = response.status_code
            raise
        except httpx.TimeoutException as exc:
            raise ProviderTimeout(response.status_code if response is not None else None) from exc
        except httpx.RequestError as exc:
            raise ProviderConnectionError(
                response.status_code if response is not None else None
            ) from exc
        except (ValueError, ValidationError) as exc:
            raise ProviderError(response.status_code if response is not None else None) from exc

    async def stream(self, request: ProviderRequest) -> AsyncGenerator[NormalizedChunk, None]:
        response: httpx.Response | None = None
        try:
            async with self.client.stream(
                "POST",
                self.url,
                headers=self.headers,
                json=self.payload(request, stream=True),
                timeout=self.timeout,
            ) as response:
                if not response.is_success:
                    if response.status_code in (400, 403, 404, 429):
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
        except ProviderError as exc:
            if response is not None and exc.upstream_status_code is None:
                exc.upstream_status_code = response.status_code
            raise
        except httpx.TimeoutException as exc:
            raise ProviderTimeout(response.status_code if response is not None else None) from exc
        except httpx.RequestError as exc:
            raise ProviderConnectionError(
                response.status_code if response is not None else None
            ) from exc
        except (ValueError, ValidationError) as exc:
            raise ProviderError(response.status_code if response is not None else None) from exc


def classify_error(status: int | None, details: Any) -> ProviderError:
    # Only recognize documented machine-readable codes. The upstream message
    # can contain credentials or request content and must never be forwarded.
    error = from_status(status) if status is not None else ProviderError()
    if not isinstance(details, dict):
        return error
    codes = (details.get("code"), details.get("type"), details.get("status"))
    if any(code in ("context_length_exceeded", "context_window_exceeded") for code in codes):
        return ProviderContextWindowExceeded(status)
    if any(
        code
        in (
            "model_not_found",
            "model_decommissioned",
            "model_permission_blocked_org",
            "model_permission_blocked_project",
            "model_terms_required",
            "NOT_FOUND",
        )
        for code in codes
    ):
        return ProviderModelUnavailable(status)
    if any(code in ("payment_required", "billing_hard_limit_reached") for code in codes):
        return ProviderBillingError(status)
    if any(code in ("insufficient_quota", "quota_exceeded") for code in codes):
        return ProviderQuotaExceeded(status)
    if any(
        code in ("rate_limit_exceeded", "too_many_requests", "RESOURCE_EXHAUSTED") for code in codes
    ):
        return ProviderRateLimited(status)
    if any(
        code in ("authentication", "permission_denied", "UNAUTHENTICATED", "PERMISSION_DENIED")
        for code in codes
    ):
        return ProviderAuthError(status)
    if any(code in ("service_unavailable", "UNAVAILABLE") for code in codes):
        return ProviderUnavailable(status)
    if any(code in ("deadline_exceeded", "DEADLINE_EXCEEDED") for code in codes):
        return ProviderTimeout(status)
    return error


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
