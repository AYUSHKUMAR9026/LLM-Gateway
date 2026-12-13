"""Quality escalation remains separate from executor failure retries/fallbacks."""

import time
from dataclasses import replace
from typing import TYPE_CHECKING

from app.core.auth import AuthContext
from app.observability.context import inc, observe
from app.observability.timing import mark
from app.providers.errors import ProviderError
from app.quality.adaptive import AdaptiveBypass
from app.quality.evaluator import EvaluationInput, Evaluator
from app.schemas.chat import ChatRequest, NormalizedResponse
from app.services.accounting import RequestAccounting
from app.services.cache_policy import digest
from app.services.cost import calculate_cost, estimate_usage
from app.services.executor import ExecutionReport

if TYPE_CHECKING:
    from app.services.gateway import Gateway

CASCADE_VERSION = "cascade-v1"


def skip_reason(chat: ChatRequest, context: AuthContext, control: str) -> str:
    if chat.stream:
        return "skipped_streaming"
    raw = chat.cache_input
    if any(raw.get(k) for k in ("tools", "functions", "tool_choice", "function_call")) or any(
        m.role == "tool" or r.get("tool_calls") or r.get("function_call")
        for m, r in zip(chat.messages, raw.get("messages", [{}] * len(chat.messages)), strict=True)
    ):
        return "skipped_tools"
    if raw.get("n", 1) != 1:
        return "multiple_choices"
    if context.cascade_mode == "off" or control.lower() == "off":
        return "disabled"
    if chat.model != "auto":
        return "explicit_model"
    return ""


def quality_profile(chat: ChatRequest, context: AuthContext, control: str, version: str) -> str:
    if skip_reason(chat, context, control):
        return "unevaluated"
    return digest(
        {
            "cascade_version": CASCADE_VERSION,
            "cascade_mode": context.cascade_mode,
            "evaluator_version": version,
            "on_uncertain": context.on_uncertain,
            "judge_mode": context.judge_mode,
            "judge_sample_rate": context.judge_sample_rate,
            "judge_model": context.judge_model,
            "judge_timeout": context.judge_timeout,
            "judge_max_per_minute": context.judge_max_per_minute,
            "max_escalations": context.cascade_max_escalations,
            "adaptive": context.cascade_adaptive_bypass,
        }
    )


class CascadeEngine:
    def __init__(self) -> None:
        self.evaluator = Evaluator()
        self.adaptive = AdaptiveBypass()

    async def run(
        self,
        gateway: "Gateway",
        chat: ChatRequest,
        response: NormalizedResponse,
        context: AuthContext,
        accounting: RequestAccounting,
        report: ExecutionReport,
        deadline: float,
    ) -> NormalizedResponse:
        reason = skip_reason(chat, context, accounting.cascade_control)
        accounting.cascade_outcome = reason or "accepted"
        if reason:
            return response
        route = accounting.route
        assert route is not None
        tiers = list(route.fallback_tiers)
        request = EvaluationInput(
            tuple(m.text for m in chat.messages), chat.max_tokens, chat.response_format
        )
        while True:
            mark("evaluate")
            target = report.final_target
            assert target is not None
            verdict = self.evaluator.evaluate(
                request,
                response.choices[0].message.content or "",
                finish_reason=response.choices[0].finish_reason,
            )
            inc("quality_verdicts", target.tier, target.name, verdict.verdict)
            observe("evaluator_duration_seconds", verdict.latency_us / 1000000)
            for check in verdict.checks:
                if check.status == "fail":
                    inc("failed_checks", check.name)
            if accounting.quality is None:
                accounting.quality = verdict
            step = {
                "step_number": len(accounting.cascade_steps) + 1,
                "tier": target.tier,
                "model": target.name,
                "deployment": target.deployment_id,
                "tokens": response.usage.total_tokens,
                "prompt_tokens": response.usage.prompt_tokens,
                "completion_tokens": response.usage.completion_tokens,
                "cost": calculate_cost(
                    response.usage.prompt_tokens,
                    response.usage.completion_tokens,
                    target.input_price_per_1m,
                    target.output_price_per_1m,
                ),
                "latency_ms": report.total_elapsed * 1000,
                "verdict": verdict.verdict,
                "score": verdict.score,
                "failed_checks": verdict.failed_checks,
                "decision": "accept",
                "reason": verdict.verdict,
            }
            accounting.cascade_steps.append(step)
            reject = verdict.verdict == "reject" or (
                verdict.verdict == "uncertain" and context.on_uncertain == "escalate"
            )
            if gateway.judge.selected(context, verdict):
                judged, row = await gateway.judge.evaluate(
                    gateway,
                    context,
                    chat,
                    response.choices[0].message.content or "",
                    deadline,
                    created_at=accounting.created_at,
                    ledger=accounting.judge_rows,
                    deterministic_verdict=verdict.verdict,
                )
                # Failed/malformed/timed-out judging accepts the answer already produced.
                reject = judged is not None and judged.verdict == "reject"
            if context.cascade_adaptive_bypass and len(accounting.cascade_steps) == 1:
                self.adaptive.observe(str(context.tenant_id), route, reject)
            if not route.fallback_tiers:
                step["decision"], step["reason"] = "skipped", "no_higher_tier"
                accounting.cascade_outcome = "none"
                break
            if not reject:
                if context.cascade_mode == "shadow":
                    step["decision"], step["reason"] = "skipped", "would_accept"
                    accounting.cascade_outcome = "none"
                break
            # Failure fallbacks may already have served a stronger tier.
            candidates = [
                m
                for m in gateway.router.models(context)
                if m.tier in tiers and m.tier != target.tier
            ]
            prompt = estimate_usage(chat, "").prompt_tokens
            candidates = [
                m
                for m in candidates
                if m.context_window >= prompt + (chat.max_tokens or 0)
                and (
                    not chat.response_format
                    or chat.response_format.get("type") == "text"
                    or m.supports_json_mode
                )
            ]
            higher = [
                m
                for m in candidates
                if ("small", "medium", "powerful").index(m.tier)
                > ("small", "medium", "powerful").index(target.tier)
            ]
            if context.cascade_mode == "shadow":
                accounting.cascade_outcome = "none"
                step["decision"] = "skipped"
                step["reason"] = (
                    "would_escalate"
                    if higher and context.cascade_max_escalations
                    else "max_escalations"
                    if higher
                    else "no_higher_tier"
                )
                break
            if len(accounting.cascade_steps) > context.cascade_max_escalations or not higher:
                step["decision"], step["reason"] = (
                    "final",
                    "max_escalations" if higher else "no_higher_tier",
                )
                if len(accounting.cascade_steps) == 1:
                    accounting.cascade_outcome = "none"
                break
            next_model = higher[0]
            estimates = [
                (await gateway.health.snapshot(d.id))["latency_ewma_ms"]
                for d in next_model.routes()
                if d.enabled
            ]
            estimated_ms = min((v for v in estimates if v is not None), default=100)
            if (deadline - time.perf_counter()) * 1000 < estimated_ms:
                step["decision"], step["reason"] = "skipped", "escalation_skipped_deadline"
                accounting.cascade_outcome = "escalation_skipped_deadline"
                break
            if gateway.limits is not None and accounting.admission is not None:
                outcome = await gateway.limits.top_up(accounting.admission, chat, next_model.name)
                if outcome not in ("ok", "skipped_redis_error"):
                    step["decision"], step["reason"] = "blocked", "escalation_blocked:" + outcome
                    accounting.cascade_outcome = "escalation_blocked"
                    break
                if outcome == "skipped_redis_error":
                    step["reason"] = "escalated_unreserved:redis_error"
                if (deadline - time.perf_counter()) * 1000 < estimated_ms:
                    step["decision"], step["reason"] = "skipped", "escalation_skipped_deadline"
                    accounting.cascade_outcome = "escalation_skipped_deadline"
                    break
            step["decision"] = "escalate"
            next_report = ExecutionReport(
                budget_seconds=max(0, deadline - time.perf_counter()), primary_model=next_model.name
            )
            try:
                response = await gateway.execute_step(chat, next_model, context, next_report)
            except ProviderError:
                # The completed cheaper answer remains available on escalation failure.
                step["decision"], step["reason"] = "blocked", "escalation_blocked:provider_error"
                accounting.cascade_outcome = "escalation_blocked"
                break
            finally:
                offset = len(report.attempts)
                report.attempts.extend(
                    replace(a, attempt_number=a.attempt_number + offset)
                    for a in next_report.attempts
                )
                report.skipped.extend(next_report.skipped)
                report.fallback_used |= next_report.fallback_used
            report.final_target = next_report.final_target
            report.total_elapsed = next_report.total_elapsed
            accounting.cascade_outcome = (
                "escalated_unreserved"
                if accounting.admission and accounting.admission.unreserved_top_ups
                else "escalated"
            )
            tiers = [t for t in tiers if t != next_model.tier]
            # Keep CPU evaluation and admission within the original absolute deadline.
            report.budget_seconds = max(0, deadline - time.perf_counter())
        if accounting.cache is not None:
            if (
                verdict.verdict != "accept"
                or reject
                or any(c.reason == "internal_error_fail_open" for c in verdict.checks)
            ):
                accounting.cache.policy = replace(accounting.cache.policy, store=False)
            accounting.cache.quality_metadata = {
                "producing_tier": target.tier,
                "producing_model": target.name,
                "escalated": len(accounting.cascade_steps) > 1,
                "steps": len(accounting.cascade_steps),
                "evaluator_version": verdict.evaluator_version,
                "verdict": verdict.verdict,
                "first_verdict": accounting.quality.verdict,
                "score": verdict.score,
                "failed_checks": verdict.failed_checks,
            }
        if accounting.route is not None:
            accounting.served_route = accounting.route.model_copy(
                update={"routed_tier": target.tier, "routed_model": target.name}
            )
        return response
