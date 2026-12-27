import asyncio
import logging
import time
from dataclasses import asdict, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.core.auth import AuthContext
from app.core.errors import GatewayError
from app.observability.correlation import update
from app.observability.timing import mark
from app.providers.errors import ProviderError
from app.quality.evaluator import EvaluationInput, QualityVerdict
from app.quality.monitor import verdict_fields
from app.registry.models import ModelEntry
from app.routing.features import ADAPTIVE_VERSION, TIERS
from app.routing.features import CONFIG as ROUTING_CONFIG
from app.routing.reasoning import effective_effort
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
        self.cache_lookup_reason: str | None = None
        self.cache_lookup_ms: float | None = None
        self.fallback_cache_rekeyed = False
        self.effective_reasoning: str | None = None
        self.cache_control = ""
        self.cache_tags = ""
        self.cache_ttl = ""
        self.cache_response: NormalizedResponse | None = None
        self.cache_text: list[str] = []
        self.cache_bytes = 0
        self.cache_finish: FinishReason | None = None
        self.cache_unsafe = False
        self.route: RouteDecision | None = None
        self.served_route: RouteDecision | None = None
        self.route_policy_hint = ""
        self.route_tier_hint = ""
        self.cascade_control = ""
        self.cascade_outcome = "none"
        self.cascade_steps: list[dict[str, Any]] = []
        self.quality: QualityVerdict | None = None
        self.cached_quality_verdict: str | None = None
        self.cached_cascade_steps: int | None = None
        self.cached_quality: dict[str, Any] | None = None
        self.judge_rows: list[dict[str, Any]] = []
        self.monitor_text: list[str] = []
        self.monitor_characters = 0
        self.monitor_finish = "stop"

    def quality_headers(self) -> dict[str, str]:
        update(cascade_outcome=self.cascade_outcome)
        return {
            "X-Gateway-Cascade": "none"
            if self.cascade_outcome in ("explicit_model", "multiple_choices")
            else self.cascade_outcome,
            "X-Gateway-Cascade-Steps": str(
                self.cached_cascade_steps
                if self.cached_cascade_steps is not None
                else len(self.cascade_steps) or 1
            ),
            "X-Gateway-Quality-Verdict": self.quality.verdict
            if self.quality
            else self.cached_quality_verdict or "not_evaluated",
        }

    def route_headers(self) -> dict[str, str]:
        route = self.served_route or self.route
        if route is not None:
            update(route_outcome=route.routed_tier)
        return route.headers() if route is not None else {}

    def delivered(self, delivered: bool) -> None:
        if self.cache is None or self.cache_service is None:
            return
        self.cache_lookup_reason = self.cache.reason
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
                self.cache.write_status = "excluded:response_too_large"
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
        if (
            self.context.credential_mode == "byok"
            and not self.cache.hit
            and self.execution is not None
            and self.execution.fallback_used
        ):
            if not self.rekey_fallback():
                self.cache.reason = "fallback_response"
                self.cache.write_status = "excluded:fallback_response"
                return
        self.cache_service.delivered(
            self.cache, response, self.id, self.model, delivered, self.error
        )

    def rekey_fallback(self) -> bool:
        if (
            self.cache is None
            or self.cache_service is None
            or self.model is None
            or self.route is None
            or self.request.model != "auto"
            or not self.cache.policy.store
            or TIERS.index(self.model.tier) < TIERS.index(self.route.routed_tier)
            or (not self.request.stream and self.context.cascade_mode != "off")
        ):
            return False
        version = (
            ROUTING_CONFIG.policy_version
            + self.context.provider_config_version
            + ":"
            + self.model.name
            + ":"
            + ADAPTIVE_VERSION
        )
        if self.request.reasoning_effort == "auto":
            version += (
                ":"
                + ADAPTIVE_VERSION
                + ":"
                + str(
                    effective_effort(self.request, self.model.provider, self.model.upstream_model)
                )
            )
        result = self.cache_service.eligible(
            self.request,
            self.context,
            self.model.cache,
            self.cache_control,
            tags_header=self.cache_tags,
            cache_version=version,
            model_ttl=self.model.cache_ttl_seconds,
            request_ttl=self.cache_ttl,
            generation_alias="auto",
            generation_snapshot=(self.cache.generations, self.cache_service.generations.ready),
            routing_policy=self.route.policy,
            tier_hint=self.route_tier_hint,
        )
        if not result.policy.store:
            return False
        result.policy = replace(result.policy, semantic=False)
        self.cache = result
        self.fallback_cache_rekeyed = True
        return True

    async def observe_cache_write(self) -> None:
        if self.cache is None or self.cache.write_done is None:
            return
        try:
            if await asyncio.wait_for(asyncio.shield(self.cache.write_done), 1):
                self.cache.write_status = "exact_stored"
            elif self.cache.write_status != "queue_full":
                self.cache.reason = "cache_write_failed"
                self.cache.write_status = "exact_failed"
        except TimeoutError:
            self.cache.reason = "cache_write_pending"
            self.cache.write_status = "pending"

    async def settle(self) -> None:
        mark("settle")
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
        if self.cascade_steps:
            cost = sum((s["cost"] for s in self.cascade_steps), Decimal(0))
            tokens = sum(s["tokens"] for s in self.cascade_steps)
        else:
            tokens = usage.total_tokens
        await self.limits.finish(self.admission, tokens, cost)

    def chunk(self, chunk: NormalizedChunk) -> None:
        for choice in chunk.choices:
            if choice.index == 0:
                content = choice.delta.content or ""
                if self.monitor_characters < 20001:
                    part = content[: 20001 - self.monitor_characters]
                    if part:
                        self.monitor_text.append(part)
                    self.monitor_characters += len(part)
                if choice.finish_reason:
                    self.monitor_finish = choice.finish_reason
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
        if self.writer.settings.log_request_bodies and self.context.credential_mode != "byok":
            self.chunks.append(chunk.model_dump(mode="json"))

    def response(self, response: NormalizedResponse) -> None:
        self.monitor_text = [(response.choices[0].message.content or "")[:20001]]
        self.monitor_finish = response.choices[0].finish_reason
        if self.cache is not None and self.cache.policy.store:
            self.cache_response = response
        self.usage = response.usage
        if self.writer.settings.log_request_bodies and self.context.credential_mode != "byok":
            self.response_body = response.model_dump(mode="json")

    def finish(self, error: BaseException | None = None) -> None:
        mark("log_enqueue")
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
        baseline_usage = (
            self.cache.entry.response.usage
            if hit and self.cache and self.cache.entry
            else self.usage
        )
        input_price = model.input_price_per_1m if model else Decimal(0)
        output_price = model.output_price_per_1m if model else Decimal(0)
        bodies = (
            self.writer.settings.log_request_bodies
            and self.context.routing_mode != "shadow"
            and self.context.credential_mode != "byok"
        )
        if bodies and self.request.stream:
            self.response_body = {"chunks": self.chunks}
        record = {
            "id": self.id,
            "attempts": self.execution.total_attempts if self.execution else 0,
            "fallback_used": self.execution.fallback_used if self.execution else False,
            "attempt_rows": [asdict(a) for a in self.execution.attempts] if self.execution else [],
            "tenant_id": self.context.tenant_id,
            "api_key_id": self.context.api_key_id,
            "requested_model": self.request.model,
            "baseline_inputs": (
                self.context.allowed_models,
                baseline_usage.prompt_tokens,
                baseline_usage.completion_tokens,
            ),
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
            "execution_diagnostics": self.execution_diagnostics(),
            "cache_status": self.cache.status if self.cache else "skipped",
            "cache_lookup_reason": self.cache_lookup_reason,
            "cache_write_status": self.cache.write_status if self.cache else None,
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
        cost_final = record["cost"]
        record.update(
            {
                "cascade_mode": self.context.cascade_mode,
                "cascade_outcome": self.cascade_outcome,
                "cascade_steps": len(self.cascade_steps),
                "escalated_from_tier": self.cascade_steps[0]["tier"]
                if len(self.cascade_steps) > 1
                else None,
                "final_tier": model.tier if model else None,
                "quality_verdict": None,
                "quality_score": None,
                "quality_failed_checks": None,
                "quality_source": None,
                "evaluation_latency_us": None,
                "judge_used": bool(self.judge_rows),
                "judge_score": None,
                "cost_final_step": cost_final,
                "cost_cascade_overhead": Decimal(0),
                "cascade_rows": self.cascade_steps,
                "judge_rows": self.judge_rows,
            }
        )
        if self.cascade_steps:
            total = sum((s["cost"] for s in self.cascade_steps), Decimal(0))
            record["cost"] = total
            record["cost_cascade_overhead"] = total - cost_final
            record["total_tokens"] = sum(s["tokens"] for s in self.cascade_steps)
            record["prompt_tokens"] = sum(s["prompt_tokens"] for s in self.cascade_steps)
            record["completion_tokens"] = sum(s["completion_tokens"] for s in self.cascade_steps)
        if self.quality is not None:
            record.update(verdict_fields(self.quality, "cascade"))
        elif self.cached_quality:
            record.update(
                {
                    "quality_verdict": self.cached_quality["verdict"],
                    "quality_score": self.cached_quality["score"],
                    "quality_failed_checks": self.cached_quality["failed_checks"],
                    "quality_source": "cascade",
                }
            )
        if self.judge_rows:
            record["cost"] += sum((j["cost"] for j in self.judge_rows), Decimal(0))
            record["judge_score"] = self.judge_rows[-1]["score"]
        if (
            self.quality is None
            and not hit
            and error is None
            and (self.monitor_text or self.request.stream)
        ):
            self.writer.quality.submit(
                record,
                EvaluationInput(
                    tuple(m.text[:20000] for m in self.request.messages[-100:]),
                    self.request.max_tokens,
                    self.request.response_format,
                ),
                "".join(self.monitor_text),
                self.monitor_finish,
                self.context.quality_sampling_rate,
                self.context,
            )
        else:
            self.writer.submit(record)

    def execution_diagnostics(self) -> dict[str, Any]:
        report = self.execution
        return {
            "initial_model": self.route.routed_model if self.route else self.request.model,
            "desired_tier": self.route.desired_tier if self.route else None,
            "initial_tier": self.route.routed_tier if self.route else None,
            "selected_health": self.route.health_status if self.route else None,
            "requested_reasoning": self.request.reasoning_effort or "provider_default",
            "effective_reasoning": (
                report.effective_reasoning
                if report and report.attempts
                else self.effective_reasoning
            )
            or ("unsupported_or_default" if self.request.reasoning_effort else "provider_default"),
            "cache_lookup_ms": self.cache_lookup_ms,
            "semantic_match_method": self.cache.match_method if self.cache else None,
            "semantic_candidates_checked": self.cache.candidates_checked if self.cache else None,
            "semantic_shadow_outcome": self.cache.shadow_outcome if self.cache else None,
            "semantic_write_status": self.cache.semantic_write_status if self.cache else None,
            "fallback_cache_rekeyed": self.fallback_cache_rekeyed,
            "fallback_reason": next(
                (a.error_type for a in report.attempts if a.error_type),
                report.skipped[0][1] if report.skipped else "eligible_fallback",
            )
            if report and report.fallback_used
            else None,
            "attempts": report.attempt_diagnostics if report else [],
        }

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
