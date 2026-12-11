import asyncio
import logging
import time
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.core.auth import AuthContext
from app.core.errors import GatewayError
from app.providers.errors import ProviderError
from app.registry.models import ModelEntry
from app.routing.router import RouteDecision
from app.schemas.chat import (
    AssistantMessage,
    ChatRequest,
    Choice,
    FinishReason,
    NormalizedChunk,
    NormalizedResponse,
    Usage,
)
from app.services.cache import CacheResult, CacheService
from app.services.cost import calculate_cost, estimate_usage
from app.services.executor import ExecutionReport
from app.services.limits import Admission, LimitService
from app.services.usage_logger import UsageLogger


class RequestAccounting:
    def __init__(
        self,
        writer: UsageLogger,
        context: AuthContext,
        request_id: UUID,
        request: ChatRequest,
        started_at: float | None = None,
        created_at: datetime | None = None,
    ) -> None:
        self.writer, self.context, self.id, self.request = writer, context, request_id, request
        self.started = started_at if started_at is not None else time.perf_counter()
        self.created_at = created_at if created_at is not None else datetime.now(UTC)
        self.execution: ExecutionReport | None = None
        self.model: ModelEntry | None = None
        self.usage: Usage | None = None
        self.generated_bytes = 0
        self.ttft: Decimal | None = None
        self.response_body: dict[str, Any] | None = None
        self.chunks: list[dict[str, Any]] = []
        self.response_started = False
        self.finished = False
        self.admission: Admission | None = None
        self.limits: LimitService | None = None
        self.partial_usage = False
        self.defer_reconcile = False
        self.defer_finish = False
        self.error: BaseException | None = None
        self._settle_lock = asyncio.Lock()
        self.cache: CacheResult | None = None
        self.cache_service: CacheService | None = None
        self.cache_control = ""
        self.cache_tags = ""
        self.cache_ttl = ""
        self.cache_response: NormalizedResponse | None = None
        self.cache_text: list[str] = []
        self.cache_bytes = 0
        self.cache_finish: FinishReason | None = None
        self.cache_unsafe = False
        self.route: RouteDecision | None = None
        self.route_policy_hint = ""
        self.route_tier_hint = ""

    def delivered(self, delivered: bool) -> None:
        if self.cache is None or self.cache_service is None:
            return
        response = self.cache_response
        if (
            self.request.stream
            and self.cache.policy.store
            and not self.cache.hit
            and delivered
            and self.error is None
            and self.cache_finish is not None
        ):
            if self.cache_bytes > self.writer.settings.cache_max_entry_bytes:
                self.cache.reason = "response_too_large"
                return
            content = "".join(self.cache_text)
            response = NormalizedResponse(
                id=str(self.id),
                model=self.request.model,
                choices=[
                    Choice(
                        message=AssistantMessage(content=content),
                        finish_reason=self.cache_finish,
                    )
                ],
                usage=self.usage or estimate_usage(self.request, content),
                cache_unsafe=self.cache_unsafe,
            )
        self.cache_service.delivered(
            self.cache, response, self.id, self.model, delivered, self.error
        )

    async def settle(self) -> None:
        async with self._settle_lock:
            if self.finished:
                return
            try:
                await self.reconcile(self.error)
            finally:
                self.finish(self.error)

    async def reconcile(self, error: BaseException | None) -> None:
        if self.admission is None or self.limits is None:
            return
        usage = self.usage
        if self.cache is not None and self.cache.hit:
            await self.limits.finish(self.admission, 0, Decimal(0))
            return
        self.partial_usage = error is not None and self.request.stream and self.generated_bytes > 0
        if self.partial_usage:
            prompt = estimate_usage(self.request, "").prompt_tokens
            completion = (self.generated_bytes + 3) // 4
            usage = Usage(
                prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
            )
            self.usage = usage
        elif error is not None:
            usage = Usage(prompt_tokens=0, completion_tokens=0, total_tokens=0)
        elif usage is None:
            prompt = estimate_usage(self.request, "").prompt_tokens
            completion = (self.generated_bytes + 3) // 4
            usage = Usage(
                prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
            )
        model = self.execution.final_target if self.execution else self.model
        cost = calculate_cost(
            usage.prompt_tokens,
            usage.completion_tokens,
            model.input_price_per_1m if model else Decimal(0),
            model.output_price_per_1m if model else Decimal(0),
        )
        await self.limits.finish(self.admission, usage.total_tokens, cost)

    def chunk(self, chunk: NormalizedChunk) -> None:
        if self.cache is not None and self.cache.policy.store and not self.cache.hit:
            self.cache_unsafe |= chunk.cache_unsafe or len(chunk.choices) > 1
            for choice in chunk.choices:
                content = choice.delta.content or ""
                self.cache_unsafe |= choice.index != 0
                self.cache_bytes += len(content.encode())
                if self.cache_bytes <= self.writer.settings.cache_max_entry_bytes:
                    if content:
                        self.cache_text.append(content)
                else:
                    self.cache_text.clear()
                if choice.finish_reason is not None:
                    self.cache_finish = choice.finish_reason
        if chunk.usage is not None:
            self.usage = chunk.usage
        for choice in chunk.choices:
            content = choice.delta.content or ""
            self.generated_bytes += len(content.encode("utf-8"))
            if content and self.ttft is None:
                self.ttft = Decimal(str((time.perf_counter() - self.started) * 1000))
        if self.writer.settings.log_request_bodies:
            self.chunks.append(chunk.model_dump(mode="json"))

    def response(self, response: NormalizedResponse) -> None:
        if self.cache is not None and self.cache.policy.store:
            self.cache_response = response
        self.usage = response.usage
        if self.writer.settings.log_request_bodies:
            self.response_body = response.model_dump(mode="json")

    def finish(self, error: BaseException | None = None) -> None:
        if self.finished:
            return
        self.finished = True
        try:
            self._finish(error)
        except Exception:
            self.writer.failed_records += 1
            logging.getLogger("gateway").warning("usage_record_failed")

    def _finish(self, error: BaseException | None) -> None:
        status, error_type = 200, None
        if isinstance(error, (asyncio.CancelledError, GeneratorExit)):
            status, error_type = 499, "client_disconnected"
        elif isinstance(error, ProviderError):
            status, error_type = error.status_code, error.code
        elif isinstance(error, GatewayError):
            status, error_type = error.status, error.code
        elif error is not None:
            status, error_type = 500, "internal_error"
        if error is not None and not self.partial_usage:
            self.usage = Usage(prompt_tokens=0, completion_tokens=0, total_tokens=0)
        estimated = error is not None or self.usage is None
        if self.usage is None:
            prompt = estimate_usage(self.request, "").prompt_tokens
            completion = (self.generated_bytes + 3) // 4
            self.usage = Usage(
                prompt_tokens=prompt,
                completion_tokens=completion,
                total_tokens=prompt + completion,
            )
        hit = self.cache is not None and self.cache.hit
        if hit:
            self.usage = Usage(prompt_tokens=0, completion_tokens=0, total_tokens=0)
            estimated = False
        if self.execution is not None and self.execution.final_target is not None:
            self.model = self.execution.final_target
        model = self.model
        input_price = model.input_price_per_1m if model else Decimal(0)
        output_price = model.output_price_per_1m if model else Decimal(0)
        bodies = self.writer.settings.log_request_bodies and self.context.routing_mode != "shadow"
        if bodies and self.request.stream:
            self.response_body = {"chunks": self.chunks}
        self.writer.submit(
            {
                "id": self.id,
                "attempts": self.execution.total_attempts if self.execution else 0,
                "fallback_used": self.execution.fallback_used if self.execution else False,
                "attempt_rows": [asdict(a) for a in self.execution.attempts]
                if self.execution
                else [],
                "tenant_id": self.context.tenant_id,
                "api_key_id": self.context.api_key_id,
                "requested_model": self.request.model,
                **self.route_fields(),
                "resolved_model": model.name if model else None,
                "provider": "cache" if hit else (model.provider if model else None),
                "upstream_model": model.upstream_model if model else None,
                "deployment_id": model.deployment_id if model else None,
                "status": "error" if error is not None else "success",
                "error_type": error_type,
                "http_status": 200 if self.response_started else status,
                **self.usage.model_dump(),
                "usage_estimated": estimated,
                "input_price_per_million": input_price,
                "output_price_per_million": output_price,
                "cost": calculate_cost(
                    self.usage.prompt_tokens,
                    self.usage.completion_tokens,
                    input_price,
                    output_price,
                ),
                "latency_ms": Decimal(str((time.perf_counter() - self.started) * 1000)),
                "time_to_first_token_ms": self.ttft,
                "stream": self.request.stream,
                "cache_status": self.cache.status if self.cache else "skipped",
                "cache_similarity": self.cache.similarity if self.cache else None,
                "shadow_outcome": self.cache.shadow_outcome if self.cache else None,
                "shadow_entry_id": self.cache.shadow_entry_id if self.cache else None,
                "shadow_saved_cost": self.cache.shadow_saved_cost if self.cache else None,
                "cache_entry_id": self.cache.entry.id if self.cache and self.cache.entry else None,
                "cache_skip_reason": (self.cache.reason if self.cache else "request_not_executed")
                if not hit
                else None,
                "saved_cost": self.cache.entry.original_cost
                if self.cache and self.cache.entry
                else None,
                "saved_tokens": self.cache.entry.response.usage.total_tokens
                if self.cache and self.cache.entry
                else None,
                "created_at": self.created_at,
                "request_body": self.request.model_dump(mode="json") if bodies else None,
                "response_body": self.response_body if bodies else None,
            }
        )

    def route_fields(self) -> dict[str, Any]:
        route = self.route
        if route is None:
            # Core executemany binds the first row's columns for the whole batch.
            # Keep explicit/off/error and routed rows identical in shape.
            return dict.fromkeys(
                (
                    "routed_tier",
                    "routed_model",
                    "route_policy",
                    "route_engine",
                    "router_version",
                    "route_confidence",
                    "route_reasons",
                    "route_overridden_by",
                    "route_latency_us",
                    "route_mode",
                    "shadow_tier",
                )
            )
        return {
            "routed_tier": route.routed_tier,
            "routed_model": route.routed_model,
            "route_policy": route.policy,
            "route_engine": route.engine,
            "router_version": route.router_version,
            "route_confidence": route.confidence,
            "route_reasons": route.reason_codes,
            "route_overridden_by": route.overridden_by,
            "route_latency_us": route.latency_us,
            "route_mode": self.context.routing_mode,
            "shadow_tier": route.routed_tier if self.context.routing_mode == "shadow" else None,
        }
