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
    ProviderCircuitOpen,
    ProviderContextWindowExceeded,
    ProviderError,
    ProviderFirstChunkTimeout,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
    RequestDeadlineExceeded,
)
from app.registry.models import ModelEntry, ModelRegistry
from app.schemas.chat import ChatRequest, NormalizedChunk, NormalizedResponse
from app.services.auth import model_allowed
from app.services.cost import estimate_usage
from app.services.health import HealthStateStore, Outcome


class CandidateSelector(Protocol):
    def select(
        self, request: ChatRequest, primary: ModelEntry
    ) -> list[ModelEntry] | Awaitable[list[ModelEntry]]: ...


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
    deployment_id: str | None = None


@dataclass
class ExecutionReport:
    attempts: list[Attempt] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    final_target: ModelEntry | None = None
    fallback_used: bool = False
    total_elapsed: float = 0
    budget_seconds: float | None = None
    primary_model: str | None = None
    rejected_context_window: int = 0
    upstream_ttft_seconds: float | None = None
    all_deployments_open: bool = False

    @property
    def total_attempts(self) -> int:
        return len(self.attempts)

    def headers(self) -> dict[str, str]:
        target = self.final_target
        headers = {
            "X-Gateway-Deployment": target.deployment_id or "" if target else "",
            "X-Gateway-Provider": target.provider if target else "",
            "X-Gateway-Model": target.upstream_model if target else "",
            "X-Gateway-Attempts": str(self.total_attempts),
            "X-Gateway-Fallback-Used": str(self.fallback_used).lower(),
        }
        if self.attempts and self.attempts[-1].http_status is not None:
            headers["X-Gateway-Upstream-Status"] = str(self.attempts[-1].http_status)
        return headers


async def wait_for(awaitable: Awaitable[Any], seconds: float) -> Any:
    return await asyncio.wait_for(awaitable, seconds)


class Executor:
    def __init__(
        self,
        providers: dict[str, LLMProvider],
        settings: Settings,
        *,
        health: HealthStateStore | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        uniform: Callable[[float, float], float] = random.uniform,
        wait: Callable[[Awaitable[Any], float], Awaitable[Any]] = wait_for,
    ) -> None:
        self.health = health
        self.providers, self.settings = providers, settings
        self.clock, self.sleep, self.uniform, self.wait = clock, sleep, uniform, wait

    def delay(self, retry_index: int, error: ProviderError, *, equal_jitter: bool = False) -> float:
        settings = self.settings
        maximum = min(settings.retry_max_delay_ms, settings.retry_base_delay_ms * 2**retry_index)
        jitter = self.uniform(maximum / 2 if equal_jitter else 0, maximum) / 1000
        if error.retry_after is not None:
            return max(jitter, min(error.retry_after, settings.retry_after_max_seconds))
        return jitter

    async def _execute(
        self,
        chat: ChatRequest,
        candidates: list[ModelEntry],
        report: ExecutionReport,
        *,
        context: AuthContext | None = None,
        mock_failure: str | None = None,
        force: bool = False,
    ) -> AsyncGenerator[NormalizedResponse | NormalizedChunk, None]:
        started = self.clock()
        budget = self.settings.request_deadline_seconds
        if report.budget_seconds is not None:
            budget = min(budget, report.budget_seconds)
        deadline = started + budget
        last: ProviderError = ProviderUnavailable()
        real_byok = (
            context is not None
            and context.credential_mode == "byok"
            and not self.settings.byok_mock_enabled
        )
        prompt = estimate_usage(chat, "").prompt_tokens
        rejected_context_window = report.rejected_context_window
        primary_name = report.primary_model or (candidates[0].name if candidates else "")
        local_counts: dict[str, int] = {}
        route_errors: dict[str, ProviderError] = {}
        terminal_routes: set[str] = set()
        if self.health is not None:
            # Cycle within each model before descending to its cross-model fallbacks.
            expanded: list[ModelEntry] = []
            for name in dict.fromkeys(c.name for c in candidates):
                group = [c for c in candidates if c.name == name]
                expanded.extend(
                    group * (1 if force else self.settings.retry_max_attempts_per_target)
                )
            candidates = expanded
        try:
            for target in candidates:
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
                provider = (
                    self.providers.get("deployment:" + target.deployment_id)
                    if target.deployment_id
                    else None
                )
                provider = provider or self.providers.get(target.provider)
                if not target.enabled or provider is None:
                    report.skipped.append((target.name, "unconfigured"))
                    if not report.attempts:
                        last = ProviderUnavailable()
                    continue
                route_key = target.deployment_id or target.name
                if route_key in terminal_routes:
                    continue
                failure = mock_failure if target.name == primary_name else None

                backoff: float | None = None
                for local in range(
                    1 if self.health is not None else self.settings.retry_max_attempts_per_target
                ):
                    remaining = deadline - self.clock()
                    if remaining < self.settings.request_min_attempt_seconds:
                        raise RequestDeadlineExceeded()
                    route_key = target.deployment_id or target.name
                    previous_error = route_errors.get(route_key)
                    if (
                        self.health is not None
                        and local_counts.get(route_key, 0)
                        and previous_error is not None
                        and previous_error.is_retryable
                    ):
                        state = await self.health.snapshot(route_key)
                        if state["circuit_state"] == "OPEN" or state["disabled"]:
                            break
                        if previous_error.retry_after is not None and (
                            previous_error.retry_after + self.settings.request_min_attempt_seconds
                            > remaining
                            or (
                                real_byok
                                and previous_error.retry_after
                                > self.settings.retry_after_max_seconds
                            )
                        ):
                            # Do not shorten a provider cooldown just to fit another attempt.
                            terminal_routes.add(route_key)
                            break
                        delay = self.delay(
                            local_counts[route_key] - 1, previous_error, equal_jitter=real_byok
                        )
                        if delay + self.settings.request_min_attempt_seconds > remaining:
                            break
                        await self.sleep(delay)
                        remaining = deadline - self.clock()
                        if remaining < self.settings.request_min_attempt_seconds:
                            raise RequestDeadlineExceeded()
                        backoff = delay * 1000
                    lease = None
                    if self.health is not None and target.deployment_id is not None:
                        route = next(d for d in target.routes() if d.id == target.deployment_id)
                        lease = await self.health.acquire(
                            target.deployment_id, route.max_concurrency, force=force
                        )
                        if lease is None and force:
                            admission_deadline = min(
                                deadline,
                                self.clock() + self.settings.health.last_resort_wait_seconds,
                            )
                            while lease is None and self.clock() < admission_deadline:
                                await self.sleep(min(0.01, admission_deadline - self.clock()))
                                lease = await self.health.acquire(
                                    target.deployment_id, route.max_concurrency, force=True
                                )
                            remaining = deadline - self.clock()
                        if lease is None:
                            report.skipped.append((target.deployment_id, "health_or_capacity"))
                            break
                    report.final_target = target
                    report.fallback_used = target.name != primary_name
                    route_key = target.deployment_id or target.name
                    local_counts[route_key] = local_counts.get(route_key, 0) + 1
                    request = ProviderRequest(
                        chat, target.upstream_model, failure, local_counts[route_key]
                    )
                    attempt = Attempt(
                        report.total_attempts + 1,
                        target.provider,
                        target.upstream_model,
                        backoff_ms_before=backoff,
                        deployment_id=target.deployment_id,
                    )
                    report.attempts.append(attempt)
                    attempt_started = self.clock()
                    emitted = False
                    ttft: float | None = None
                    chunk_count = byte_count = 0
                    retry_after: float | None = None
                    try:
                        if not chat.stream:
                            response = await self.wait(provider.complete(request), remaining)
                            byte_count = len(
                                (response.choices[0].message.content or "").encode("utf-8")
                            )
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
                                    if real_byok and not emitted:
                                        raise ProviderFirstChunkTimeout() from None
                                    raise ProviderTimeout() from None
                                chunk_count += 1
                                content_bytes = sum(
                                    len((c.delta.content or "").encode("utf-8"))
                                    for c in chunk.choices
                                )
                                byte_count += content_bytes
                                if content_bytes and ttft is None:
                                    ttft = (self.clock() - attempt_started) * 1000
                                    report.upstream_ttft_seconds = (
                                        sum(a.latency_ms for a in report.attempts[:-1]) + ttft
                                    ) / 1000
                                emitted = True
                                yield chunk
                    except TimeoutError:
                        last = RequestDeadlineExceeded()
                        attempt.error_type = last.code
                        raise last from None
                    except ProviderError as exc:
                        last = exc
                        route_errors[route_key] = exc
                        retry_after = exc.retry_after
                        attempt.error_type = exc.code
                        attempt.http_status = exc.upstream_status_code
                        if emitted or isinstance(exc, RequestDeadlineExceeded):
                            raise
                        if real_byok and isinstance(exc, ProviderFirstChunkTimeout):
                            # The provider may already have accepted a generation; do not
                            # immediately issue the same potentially billable request again.
                            terminal_routes.add(route_key)
                            break
                        if isinstance(exc, ProviderContextWindowExceeded):
                            rejected_context_window = target.context_window
                            report.rejected_context_window = rejected_context_window
                            break
                        if isinstance(exc, ProviderAuthError):
                            terminal_routes.add(route_key)
                            logging.getLogger("gateway").error(
                                "provider_auth_error", extra={"provider": target.provider}
                            )
                            break
                        if not exc.is_retryable:
                            if self.health is not None and not isinstance(exc, ProviderBadRequest):
                                terminal_routes.add(route_key)
                                break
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
                        if real_byok and attempt.error_type == last.code:
                            logging.getLogger("gateway").info(
                                "provider_attempt_failed",
                                extra={
                                    "provider": target.provider,
                                    "deployment_id": target.deployment_id,
                                    "upstream_model": target.upstream_model,
                                    "upstream_status": attempt.http_status,
                                    "upstream_error_code": last.upstream_error_code,
                                    "upstream_error_summary": last.upstream_error_summary,
                                    "upstream_retry_after_seconds": last.retry_after,
                                    "backoff_ms_before": attempt.backoff_ms_before,
                                    "attempt_number": attempt.attempt_number,
                                    "code": last.code,
                                    "reason": last.message,
                                    "stream": chat.stream,
                                    "duration_ms": round(attempt.latency_ms, 3),
                                },
                            )
                        if self.health is not None and lease is not None:
                            await self.health.release(
                                lease,
                                Outcome(
                                    error=attempt.error_type,
                                    latency_ms=attempt.latency_ms,
                                    ttft_ms=ttft,
                                    chunks=chunk_count,
                                    bytes=byte_count,
                                    retry_after=retry_after,
                                ),
                            )
                    if self.health is not None:
                        break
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
            if not real_byok:
                last.status_code = 502
            raise last
        finally:
            report.total_elapsed = self.clock() - started

    async def _balanced_execute(
        self,
        chat: ChatRequest,
        candidates: list[ModelEntry],
        report: ExecutionReport,
        *,
        context: AuthContext | None = None,
        mock_failure: str | None = None,
    ) -> AsyncGenerator[NormalizedResponse | NormalizedChunk, None]:
        committed = False
        async with aclosing(
            self._execute(chat, candidates, report, context=context, mock_failure=mock_failure)
        ) as results:
            try:
                async for result in results:
                    committed = True
                    yield result
                return
            except ProviderError as error:
                if self.health is None or isinstance(
                    error, (ProviderBadRequest, RequestDeadlineExceeded)
                ):
                    raise
                # Never restart a committed stream.
                if committed:
                    raise
                eligible: list[tuple[float, ModelEntry]] = []
                prompt = estimate_usage(chat, "").prompt_tokens
                for target in candidates:
                    if target.deployment_id is None or not target.enabled:
                        continue
                    if context is not None and not model_allowed(context, target.name):
                        continue
                    if (
                        prompt + (chat.max_tokens or 0) > target.context_window
                        or target.context_window <= report.rejected_context_window
                    ):
                        continue
                    h = await self.health.snapshot(target.deployment_id)
                    if h["disabled"]:
                        continue
                    route = next(d for d in target.routes() if d.id == target.deployment_id)
                    saturated = (
                        route.max_concurrency is not None
                        and h["in_flight"] >= route.max_concurrency
                    )
                    probes_full = (
                        self.settings.health.enabled
                        and h["circuit_state"] == "HALF_OPEN"
                        and h["probes"] >= self.settings.health.probe_concurrency
                    )
                    if h["circuit_state"] != "OPEN" and not saturated and not probes_full:
                        raise error
                    eligible.append((h["time_until_next_state_change"], target))
                if not eligible:
                    if not candidates:
                        raise ProviderUnavailable(retry_after=1) from None
                    raise error
                delay, target = min(eligible, key=lambda item: item[0])
                if (
                    context is not None
                    and context.credential_mode == "byok"
                    and not self.settings.byok_mock_enabled
                ):
                    snapshots = [
                        await self.health.snapshot(t.deployment_id or "") for _, t in eligible
                    ]
                    report.all_deployments_open = all(
                        h["circuit_state"] == "OPEN" for h in snapshots
                    )
                    # Respect provider cooldowns for customer-owned credentials. Preserve
                    # the actual failed attempt instead of forcing another billable probe.
                    if report.attempts:
                        raise error
                    if report.all_deployments_open:
                        raise ProviderCircuitOpen(retry_after=max(1, delay)) from None
                    raise ProviderUnavailable(retry_after=max(1, delay)) from None
                remaining = (
                    report.budget_seconds
                    if report.budget_seconds is not None
                    else self.settings.request_deadline_seconds
                ) - report.total_elapsed
                report.budget_seconds = remaining
                forced_committed = False
                try:
                    async with aclosing(
                        self._execute(
                            chat,
                            [target],
                            report,
                            context=context,
                            mock_failure=mock_failure,
                            force=True,
                        )
                    ) as probe:
                        async for result in probe:
                            forced_committed = True
                            yield result
                        return
                except RequestDeadlineExceeded:
                    raise
                except ProviderError:
                    if forced_committed:
                        raise
                    snapshots = [
                        await self.health.snapshot(t.deployment_id or "") for _, t in eligible
                    ]
                    report.all_deployments_open = all(
                        h["circuit_state"] == "OPEN" for h in snapshots
                    )
                    retry_after = min(h["time_until_next_state_change"] for h in snapshots)
                    raise ProviderUnavailable(retry_after=max(1, retry_after)) from None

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
        try:
            async with aclosing(
                self._balanced_execute(
                    chat, candidates, report, context=context, mock_failure=mock_failure
                )
            ) as results:
                async for result in results:
                    yield result
        finally:
            report.total_elapsed = self.clock() - started
