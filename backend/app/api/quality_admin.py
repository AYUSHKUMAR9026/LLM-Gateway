"""Administrative quality controls. Evaluation never calls models or logs content."""

from collections import Counter
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import aliased

from app.core.auth import authenticate_admin
from app.core.errors import GatewayError
from app.db.models import JudgeCall, RequestCascadeStep, RequestLog, Tenant
from app.quality.evaluator import EvaluationInput, Evaluator
from app.quality.settings import QualitySettings
from app.schemas.chat import Message

router = APIRouter(prefix="/admin", dependencies=[Depends(authenticate_admin)])


class EvaluationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[Message] = Field(min_length=1, max_length=1000)
    params: dict[str, Any] = Field(default_factory=dict)
    response_text: str = Field(max_length=1000000)
    finish_reason: str = Field(default="stop", max_length=50)


@router.post("/quality/evaluate")
async def evaluate(body: EvaluationBody) -> dict[str, Any]:
    # Construct a narrow input rather than forwarding arbitrary caller parameters.
    maximum = body.params.get("max_tokens")
    fmt = body.params.get("response_format")
    result = Evaluator().evaluate(
        EvaluationInput(
            tuple(m.text for m in body.messages),
            maximum if isinstance(maximum, int) and maximum > 0 else None,
            fmt if isinstance(fmt, dict) else None,
        ),
        body.response_text,
        finish_reason=body.finish_reason,
    )
    return {**asdict(result), "limitation": "Quality evaluation is not a correctness guarantee."}


def tenant_quality(tenant: Tenant) -> dict[str, Any]:
    return {name: getattr(tenant, name) for name in QualitySettings.model_fields}


@router.get("/tenants/{tenant_id}/quality")
async def quality_settings(tenant_id: UUID, request: Request) -> QualitySettings:
    async with request.app.state.database.sessions() as session:
        tenant = await session.get(Tenant, tenant_id)
        if tenant is None:
            raise GatewayError(404, "Tenant not found.", "tenant_not_found")
        return QualitySettings.model_validate(tenant_quality(tenant))


@router.patch("/tenants/{tenant_id}/quality")
async def patch(tenant_id: UUID, body: dict[str, Any], request: Request) -> QualitySettings:
    async with request.app.state.database.sessions.begin() as session:
        tenant = await session.get(Tenant, tenant_id)
        if tenant is None:
            raise GatewayError(404, "Tenant not found.", "tenant_not_found")
        current = tenant_quality(tenant)
        try:
            updated = QualitySettings.model_validate({**current, **body})
        except ValidationError:
            raise GatewayError(
                400, "Invalid quality settings.", "invalid_quality_settings"
            ) from None
        if updated.judge_mode != "off":
            model = next(
                (
                    m
                    for m in request.app.state.gateway.models.models
                    if m.name == updated.judge_model
                ),
                None,
            )
            if (
                model is None
                or not model.enabled
                or (tenant.allowed_models is not None and model.name not in tenant.allowed_models)
            ):
                raise GatewayError(400, "Judge model is not allowed.", "invalid_judge_model")
        for name, value in updated.model_dump().items():
            setattr(tenant, name, value)
    await request.app.state.invalidation.invalidate(tenant_id=tenant_id)
    return updated


@router.get("/quality/stats")
async def quality_stats(request: Request, tenant_id: UUID | None = None) -> dict[str, Any]:
    filters = [RequestLog.created_at >= datetime.now(UTC) - timedelta(days=30)]
    if tenant_id is not None:
        filters.append(RequestLog.tenant_id == tenant_id)
    dimensions = [
        RequestLog.tenant_id,
        RequestLog.resolved_model,
        RequestLog.final_tier,
        func.date_trunc("day", RequestLog.created_at).label("day"),
    ]
    async with request.app.state.database.sessions() as session:
        groups = (
            (
                await session.execute(
                    select(
                        *dimensions,
                        func.count().label("samples"),
                        func.avg(
                            case(
                                (
                                    and_(
                                        RequestLog.quality_verdict == "accept",
                                        RequestLog.quality_score > 0,
                                    ),
                                    1.0,
                                ),
                                else_=0.0,
                            )
                        ).label("heuristic_pass_rate"),
                        func.avg(
                            case((RequestLog.quality_verdict == "uncertain", 1.0), else_=0.0)
                        ).label("uncertain_rate"),
                    )
                    .where(*filters, RequestLog.quality_verdict.is_not(None))
                    .group_by(*dimensions)
                )
            )
            .mappings()
            .all()
        )
        latency = (
            await session.execute(
                select(
                    *[
                        func.percentile_cont(p).within_group(RequestLog.evaluation_latency_us)
                        for p in (0.5, 0.95, 0.99)
                    ]
                ).where(*filters)
            )
        ).one()
        checks = (
            (
                await session.execute(
                    select(func.unnest(RequestLog.quality_failed_checks)).where(*filters)
                )
            )
            .scalars()
            .all()
        )
        judges = (
            (
                await session.execute(
                    select(
                        JudgeCall.status,
                        func.count().label("calls"),
                        func.sum(JudgeCall.tokens).label("tokens"),
                        func.sum(JudgeCall.cost).label("cost"),
                        func.avg(
                            case(
                                (JudgeCall.verdict == JudgeCall.deterministic_verdict, 1.0),
                                else_=0.0,
                            )
                        )
                        .filter(
                            JudgeCall.deterministic_verdict.in_(("accept", "reject")),
                            JudgeCall.status == "ok",
                        )
                        .label("agreement"),
                        func.count()
                        .filter(
                            JudgeCall.deterministic_verdict.in_(("accept", "reject")),
                            JudgeCall.status == "ok",
                        )
                        .label("agreement_samples"),
                    )
                    .join(RequestLog, RequestLog.id == JudgeCall.request_log_id)
                    .where(*filters)
                    .group_by(JudgeCall.status)
                )
            )
            .mappings()
            .all()
        )
    monitor = request.app.state.usage_logger.quality
    return {
        "data": [dict(row) for row in groups],
        "failed_checks": dict(Counter(checks)),
        "evaluation_latency_us": dict(zip(("p50", "p95", "p99"), latency, strict=True)),
        "judge_usage": [dict(row) for row in judges],
        "monitoring_queue_drops": monitor.dropped,
        "evaluator_failures": monitor.evaluator.failures
        + request.app.state.gateway.cascades.evaluator.failures,
        "limitation": "Heuristic pass rate is not a correctness guarantee.",
    }


@router.get("/cascade/stats")
async def cascade_stats(request: Request, tenant_id: UUID | None = None) -> dict[str, Any]:
    filters = [
        RequestLog.created_at >= datetime.now(UTC) - timedelta(days=30),
        RequestLog.cascade_mode.is_not(None),
    ]
    if tenant_id is not None:
        filters.append(RequestLog.tenant_id == tenant_id)
    async with request.app.state.database.sessions() as session:
        dimensions = [RequestLog.cascade_outcome, RequestLog.final_tier, RequestLog.route_reasons]
        final_step = aliased(RequestCascadeStep)
        rows = (
            (
                await session.execute(
                    select(
                        *dimensions,
                        func.count().label("requests"),
                        func.sum(RequestLog.cost_cascade_overhead).label("cost_overhead"),
                        func.sum(RequestLog.cost).label("cost"),
                        func.sum(
                            func.coalesce(final_step.prompt_tokens, RequestLog.prompt_tokens)
                        ).label("prompt_tokens"),
                        func.sum(
                            func.coalesce(
                                final_step.completion_tokens, RequestLog.completion_tokens
                            )
                        ).label("completion_tokens"),
                    )
                    .outerjoin(
                        final_step,
                        and_(
                            final_step.request_log_id == RequestLog.id,
                            final_step.step_number == RequestLog.cascade_steps,
                        ),
                    )
                    .where(*filters)
                    .group_by(*dimensions)
                )
            )
            .mappings()
            .all()
        )
        reasons = (
            await session.execute(
                select(RequestCascadeStep.reason, func.count())
                .join(RequestLog)
                .where(*filters, RequestCascadeStep.decision.in_(("blocked", "skipped", "final")))
                .group_by(RequestCascadeStep.reason)
            )
        ).all()
        initial_tier = RequestLog.routed_tier
        rates = (
            await session.execute(
                select(
                    initial_tier,
                    RequestLog.route_reasons,
                    func.count(),
                    func.sum(case((RequestLog.cascade_steps > 1, 1), else_=0)),
                )
                .where(*filters, RequestLog.requested_model == "auto")
                .group_by(initial_tier, RequestLog.route_reasons)
            )
        ).all()
        added = (
            select(
                RequestCascadeStep.request_log_id,
                func.sum(RequestCascadeStep.latency_ms).label("added_ms"),
            )
            .join(RequestLog)
            .where(
                *filters,
                RequestLog.cascade_steps > 1,
                RequestCascadeStep.step_number < RequestLog.cascade_steps,
            )
            .group_by(RequestCascadeStep.request_log_id)
            .subquery()
        )
        latency = (
            await session.execute(
                select(
                    *[
                        func.percentile_cont(p).within_group(added.c.added_ms)
                        for p in (0.5, 0.95, 0.99)
                    ]
                )
            )
        ).one()
    gateway = request.app.state.gateway
    strongest = max(
        (m for m in gateway.models.models if m.enabled),
        key=lambda m: ("small", "medium", "powerful").index(m.tier),
        default=None,
    )
    baseline = (
        sum(
            (
                (
                    row["prompt_tokens"] * strongest.input_price_per_1m
                    + row["completion_tokens"] * strongest.output_price_per_1m
                )
                / 1000000
                for row in rows
            ),
            0,
        )
        if strongest
        else None
    )
    grouped: dict[tuple[str, str], list[int]] = {}
    for tier, codes, count, escalations in rates:
        key = str(tier), next((r for r in codes or [] if r.startswith("task_")), "other")
        values = grouped.setdefault(key, [0, 0])
        values[0] += count
        values[1] += escalations
    return {
        "data": [dict(row) for row in rows],
        "skipped_or_blocked_reasons": dict(reasons),
        "added_provider_latency_ms": dict(zip(("p50", "p95", "p99"), latency, strict=True)),
        "always_highest_notional_baseline": baseline,
        "estimated_notional_savings": baseline - sum((row["cost"] for row in rows), 0)
        if baseline is not None
        else None,
        "escalation_rates": [
            {
                "initial_tier": key[0],
                "route_reason_class": key[1],
                "n": value[0],
                "escalations": value[1],
                "rate": value[1] / value[0],
            }
            for key, value in grouped.items()
        ],
        "baseline_note": (
            "Uses final-answer tokens and first configured highest-tier alias prices; "
            "excludes unknown counterfactual output lengths. Judge cost is included in "
            "charged totals. Not measured savings."
        ),
        "monitoring_queue_drops": request.app.state.usage_logger.quality.dropped,
        "adaptive": dict(gateway.cascades.adaptive.counters),
    }
