"""Request execution policy. Selectors may replace static ordering in Phase 4."""

import asyncio
import logging
import random
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import Any, Protocol

from app.core.auth import AuthContext
from app.core.config import Settings
from app.providers.base import LLMProvider, ProviderRequest
from app.providers.errors import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderContextWindowExceeded,
    ProviderError,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
    RequestDeadlineExceeded,
)
from app.registry.models import ModelEntry, ModelRegistry
from app.schemas.chat import ChatRequest, NormalizedChunk, NormalizedResponse
from app.services.auth import model_allowed
from app.services.cost import estimate_usage


class CandidateSelector(Protocol):
    def select(self, request: ChatRequest, primary: ModelEntry) -> list[ModelEntry]: ...


class StaticFallbackSelector:
    def __init__(self, registry: ModelRegistry) -> None:
        self.registry = registry

    def select(self, request: ChatRequest, primary: ModelEntry) -> list[ModelEntry]:
        return self.registry.chain(primary)


@dataclass
class Attempt:
    attempt_number: int
    provider: str
    upstream_model: str
    status: str = "error"
    error_type: str | None = None
    http_status: int | None = None
    latency_ms: float = 0
    backoff_ms_before: float | None = None


@dataclass
class ExecutionReport:
    attempts: list[Attempt] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    final_target: ModelEntry | None = None
    fallback_used: bool = False
    total_elapsed: float = 0
    budget_seconds: float | None = None

    @property
    def total_attempts(self) -> int:
        return len(self.attempts)

    def headers(self) -> dict[str, str]:
        target = self.final_target
        return {
            "X-Gateway-Provider": target.provider if target else "",
            "X-Gateway-Model": target.upstream_model if target else "",
            "X-Gateway-Attempts": str(self.total_attempts),
            "X-Gateway-Fallback-Used": str(self.fallback_used).lower(),
        }


async def wait_for(awaitable: Awaitable[Any], seconds: float) -> Any:
    return await asyncio.wait_for(awaitable, seconds)


class Executor:
    def __init__(
        self,
        providers: dict[str, LLMProvider],
        settings: Settings,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        uniform: Callable[[float, float], float] = random.uniform,
        wait: Callable[[Awaitable[Any], float], Awaitable[Any]] = wait_for,
    ) -> None:
        self.providers, self.settings = providers, settings
        self.clock, self.sleep, self.uniform, self.wait = clock, sleep, uniform, wait

    def delay(self, retry_index: int, error: ProviderError) -> float:
        settings = self.settings
        jitter = (
            self.uniform(
                0, min(settings.retry_max_delay_ms, settings.retry_base_delay_ms * 2**retry_index)
            )
            / 1000
        )
        if error.retry_after is not None:
            return max(jitter, min(error.retry_after, settings.retry_after_max_seconds))
        return jitter

    async def execute(
        self,
        chat: ChatRequest,
        candidates: list[ModelEntry],
        report: ExecutionReport,
        *,
        context: AuthContext | None = None,
        mock_failure: str | None = None,
    ) -> AsyncGenerator[NormalizedResponse | NormalizedChunk, None]:
        started = self.clock()
        budget = self.settings.request_deadline_seconds
        if report.budget_seconds is not None:
            budget = min(budget, report.budget_seconds)
        deadline = started + budget
        last: ProviderError = ProviderUnavailable()
        prompt = estimate_usage(chat, "").prompt_tokens
        rejected_context_window = 0
        try:
            for index, target in enumerate(candidates):
                if report.total_attempts >= self.settings.request_max_total_attempts:
                    break
                if context is not None and not model_allowed(context, target.name):
                    report.skipped.append((target.name, "not_allowed"))
                    continue
                if (
                    prompt + (chat.max_tokens or 0) > target.context_window
                    or target.context_window <= rejected_context_window
                ):
                    report.skipped.append((target.name, "context_window"))
                    if not report.attempts or isinstance(last, ProviderContextWindowExceeded):
                        last = ProviderContextWindowExceeded()
                    continue
                provider = self.providers.get(target.provider)
                if not target.enabled or provider is None:
                    report.skipped.append((target.name, "unconfigured"))
                    if not report.attempts:
                        last = ProviderUnavailable()
                    continue
                failure = mock_failure if index == 0 else None

                backoff: float | None = None
                for local in range(self.settings.retry_max_attempts_per_target):
                    remaining = deadline - self.clock()
                    if remaining < self.settings.request_min_attempt_seconds:
                        raise RequestDeadlineExceeded()
                    report.final_target = target
                    report.fallback_used = index > 0
                    request = ProviderRequest(chat, target.upstream_model, failure, local + 1)
                    attempt = Attempt(
                        report.total_attempts + 1,
                        target.provider,
                        target.upstream_model,
                        backoff_ms_before=backoff,
                    )
                    report.attempts.append(attempt)
                    attempt_started = self.clock()
                    emitted = False
                    try:
                        if not chat.stream:
                            response = await self.wait(provider.complete(request), remaining)
                            attempt.status = "success"
                            attempt.http_status = 200
                            yield response
                            return
                        async with aclosing(provider.stream(request)) as chunks:
                            while True:
                                remaining = deadline - self.clock()
                                if remaining <= 0:
                                    raise RequestDeadlineExceeded()
                                timeout = (
                                    self.settings.stream_idle_timeout_seconds
                                    if emitted
                                    else self.settings.first_chunk_timeout_seconds
                                )
                                try:
                                    chunk = await self.wait(anext(chunks), min(remaining, timeout))
                                except StopAsyncIteration:
                                    if not emitted:
                                        raise ProviderError() from None
                                    attempt.status = "success"
                                    attempt.http_status = 200
                                    return
                                except TimeoutError:
                                    if self.clock() >= deadline:
                                        raise RequestDeadlineExceeded() from None
                                    raise ProviderTimeout() from None
                                emitted = True
                                yield chunk
                    except TimeoutError:
                        last = RequestDeadlineExceeded()
                        attempt.error_type, attempt.http_status = last.code, last.status_code
                        raise last from None
                    except ProviderError as exc:
                        last = exc
                        attempt.error_type = exc.code
                        attempt.http_status = exc.upstream_status_code or exc.status_code
                        if emitted or isinstance(exc, RequestDeadlineExceeded):
                            raise
                        if isinstance(exc, ProviderContextWindowExceeded):
                            rejected_context_window = target.context_window
                            break
                        if isinstance(exc, ProviderAuthError):
                            logging.getLogger("gateway").error(
                                "provider_auth_error", extra={"provider": target.provider}
                            )
                            break
                        if not exc.is_retryable:
                            raise
                    except BaseException as exc:
                        attempt.error_type = (
                            "client_disconnected"
                            if isinstance(exc, (asyncio.CancelledError, GeneratorExit))
                            else "internal_error"
                        )
                        raise
                    finally:
                        attempt.latency_ms = (self.clock() - attempt_started) * 1000
                    if local + 1 >= self.settings.retry_max_attempts_per_target:
                        break
                    if report.total_attempts >= self.settings.request_max_total_attempts:
                        break
                    delay = self.delay(local, last)
                    remaining = deadline - self.clock()
                    # An upstream wait that cannot fit should not consume the fallback's budget.
                    if (
                        last.retry_after is not None
                        and last.retry_after + self.settings.request_min_attempt_seconds > remaining
                    ):
                        break
                    if delay + self.settings.request_min_attempt_seconds > remaining:
                        break
                    await self.sleep(delay)
                    backoff = delay * 1000
            if deadline - self.clock() < self.settings.request_min_attempt_seconds:
                raise RequestDeadlineExceeded()
            if isinstance(last, (ProviderBadRequest, ProviderRateLimited)):
                raise last
            last.status_code = 502
            raise last
        finally:
            report.total_elapsed = self.clock() - started
