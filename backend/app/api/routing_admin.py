"""Administrative routing controls; simulation never calls a provider or logs content."""

from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select

from app.core.auth import AuthContext, authenticate_admin
from app.core.errors import GatewayError
from app.db.models import RequestLog, Tenant
from app.routing.features import CONFIG, TIERS, Policy, Tier
from app.routing.router import RouteDecision
from app.schemas.chat import ChatRequest, Message

router = APIRouter(prefix="/admin", dependencies=[Depends(authenticate_admin)])


class RoutingPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["off", "shadow", "on"] | None = None
    policy: Policy | None = None
    default_tier: Tier | None = None
    engine: Literal["rules", "ml"] | None = None

    @model_validator(mode="after")
    def nonnull(self) -> "RoutingPatch":
        if any(getattr(self, field) is None for field in self.model_fields_set):
            raise ValueError("Routing settings cannot be null")
        return self


class Simulation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: UUID
    messages: list[Message] = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    policy: Policy | None = None


def tenant_context(tenant: Tenant) -> AuthContext:
    return AuthContext(
        tenant.id,
        tenant.slug,
        tenant.id,
        tuple(tenant.allowed_models) if tenant.allowed_models is not None else None,
        routing_mode=tenant.routing_mode,
        routing_policy=tenant.routing_policy,
        routing_default_tier=tenant.routing_default_tier,
        routing_engine=tenant.routing_engine,
    )


@router.get("/routing/config")
async def config(request: Request) -> dict[str, Any]:
    service = request.app.state.gateway.router
    return {
        **CONFIG.model_dump(),
        "tiers": list(TIERS),
        "models_per_tier": {
            t: [m.name for m in service.registry.models if m.tier == t and m.enabled and m.routing]
            for t in TIERS
        },
        "artifact": service.artifact.model_dump(exclude={"models"}) if service.artifact else None,
    }


@router.patch("/tenants/{tenant_id}/routing")
async def patch(tenant_id: UUID, body: RoutingPatch, request: Request) -> dict[str, str]:
    service = request.app.state.gateway.router
    async with request.app.state.database.sessions.begin() as session:
        tenant = await session.get(Tenant, tenant_id)
        if tenant is None:
            raise GatewayError(404, "Tenant not found.", "tenant_not_found")
        context = tenant_context(tenant)
        updates = {"routing_" + k: v for k, v in body.model_dump(exclude_unset=True).items()}
        context = replace(context, **updates)
        if context.routing_mode != "off" and not service.models(context):
            raise GatewayError(400, "No allowed routing models.", "routing_models_missing")
        for key, value in updates.items():
            setattr(tenant, key, value)
        result = {
            key: getattr(tenant, key)
            for key in ("routing_mode", "routing_policy", "routing_default_tier", "routing_engine")
        }
    await request.app.state.invalidation.invalidate(tenant_id=tenant_id)
    return result


@router.post("/routing/simulate")
async def simulate(body: Simulation, request: Request) -> RouteDecision:
    async with request.app.state.database.sessions() as session:
        tenant = await session.get(Tenant, body.tenant_id)
        if tenant is None:
            raise GatewayError(404, "Tenant not found.", "tenant_not_found")
        context = tenant_context(tenant)
    chat = ChatRequest.model_validate(
        {**body.params, "model": "auto", "messages": [m.model_dump() for m in body.messages]}
    )
    return request.app.state.gateway.router.decide(chat, context, body.policy or "")  # type: ignore[no-any-return]


@router.get("/routing/stats")
async def stats(request: Request, tenant_id: UUID | None = None) -> dict[str, Any]:
    # Bounded reporting window, SQL aggregates; no prompt content is read.
    since = datetime.now(UTC) - timedelta(days=30)
    filters = [RequestLog.created_at >= since, RequestLog.route_mode.is_not(None)]
    if tenant_id is not None:
        filters.append(RequestLog.tenant_id == tenant_id)
    dimensions = [
        RequestLog.routed_tier,
        RequestLog.route_policy,
        RequestLog.route_engine,
        RequestLog.route_reasons,
        RequestLog.shadow_tier,
        RequestLog.requested_model,
    ]
    async with request.app.state.database.sessions() as session:
        rows = (
            await session.execute(
                select(*dimensions, func.count()).where(*filters).group_by(*dimensions)
            )
        ).all()
        latency = (
            await session.execute(
                select(
                    func.percentile_cont(0.50).within_group(RequestLog.route_latency_us),
                    func.percentile_cont(0.95).within_group(RequestLog.route_latency_us),
                    func.percentile_cont(0.99).within_group(RequestLog.route_latency_us),
                ).where(*filters)
            )
        ).one()
        usage = (
            await session.execute(
                select(
                    RequestLog.routed_model,
                    func.sum(RequestLog.prompt_tokens),
                    func.sum(RequestLog.completion_tokens),
                    func.sum(RequestLog.cost),
                )
                .where(*filters, RequestLog.route_mode == "on")
                .group_by(RequestLog.routed_model)
            )
        ).all()
    tiers: Counter[str] = Counter()
    policies: Counter[str] = Counter()
    engines: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    agreement = shadow_total = 0
    models = request.app.state.gateway.models.models
    by_alias = {m.name: m for m in models}
    by_alias.update({f"{d.provider}/{d.upstream_model}": m for m in models for d in m.routes()})
    for tier, policy, engine, codes, shadow, requested, count in rows:
        tiers[tier] += count
        policies[policy] += count
        engines[engine] += count
        reasons.update({code: count for code in codes or []})
        if shadow:
            shadow_total += count
            if requested in by_alias and by_alias[requested].tier == shadow:
                agreement += count
    powerful = sorted(
        (m for m in models if m.enabled and m.tier == "powerful"),
        key=lambda m: (m.route_priority, m.name),
    )
    baseline = (
        sum(
            (p * powerful[0].input_price_per_1m + c * powerful[0].output_price_per_1m) / 1_000_000
            for _, p, c, _ in usage
        )
        if powerful
        else None
    )
    actual = sum(cost for _, _, _, cost in usage)
    return {
        "since": since.isoformat(),
        "tier": dict(tiers),
        "policy": dict(policies),
        "engine": dict(engines),
        "reason_codes": dict(reasons),
        "shadow_samples": shadow_total,
        "shadow_agreement_rate": agreement / shadow_total if shadow_total else None,
        "latency_us": dict(zip(("p50", "p95", "p99"), latency, strict=True)),
        "fallback_to_default": reasons["fallback_default"],
        "process_router_failures": request.app.state.gateway.router.failures,
        "notional_savings": float(baseline - actual) if baseline is not None else None,
        "baseline_model": powerful[0].name if powerful else None,
        "savings_note": (
            "30-day live routed tokens at configured powerful alias prices minus logged cost; "
            "free-tier prices are notional; cache hits have zero billed tokens."
        ),
    }
