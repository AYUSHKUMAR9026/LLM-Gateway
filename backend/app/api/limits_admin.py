from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime

from app.core.auth import authenticate_admin
from app.core.errors import GatewayError
from app.repositories.budgets import BudgetRepository
from app.schemas.limits import BudgetSettings, RateLimits
from app.services.budget_admin import LimitsAdmin, event_view

router = APIRouter(prefix="/admin", dependencies=[Depends(authenticate_admin)])
Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=100)]


def service(request: Request) -> LimitsAdmin:
    return LimitsAdmin(request.app.state.limits, request.app.state.invalidation)


@router.get("/redis")
async def redis_metrics(request: Request, limit: Limit = 50) -> dict[str, Any]:
    runtime = request.app.state.redis
    return {
        **runtime.metrics.snapshot(limit),
        "runtime_counters": dict(runtime.counters),
        "accounting_counters": dict(request.app.state.limits.counters),
    }


@router.get("/tenants/{identity}/rate-limits")
async def tenant_rates(identity: UUID, request: Request) -> RateLimits:
    return await service(request).rates("tenants", identity)


@router.put("/tenants/{identity}/rate-limits")
async def set_tenant_rates(identity: UUID, data: RateLimits, request: Request) -> RateLimits:
    return await service(request).rates("tenants", identity, data)


@router.get("/keys/{identity}/rate-limits")
async def key_rates(identity: UUID, request: Request) -> RateLimits:
    return await service(request).rates("keys", identity)


@router.put("/keys/{identity}/rate-limits")
async def set_key_rates(identity: UUID, data: RateLimits, request: Request) -> RateLimits:
    return await service(request).rates("keys", identity, data)


@router.get("/tenants/{identity}/budget")
async def budget(identity: UUID, request: Request) -> dict[str, Any]:
    admin = service(request)
    return await admin.snapshot(await admin.tenant(identity))


@router.put("/tenants/{identity}/budget")
async def set_budget(identity: UUID, data: BudgetSettings, request: Request) -> dict[str, Any]:
    admin = service(request)
    return await admin.snapshot(await admin.tenant(identity, data))


@router.get("/budgets")
async def budgets(
    request: Request,
    offset: Offset = 0,
    limit: Limit = 50,
    state: Literal["ok", "warning", "exceeded"] | None = None,
) -> dict[str, Any]:
    admin = service(request)
    async with admin.limits.sessions() as session:
        tenants = await BudgetRepository(session).tenants()
    values = [await admin.snapshot(tenant) for tenant in tenants]
    if state is not None:
        values = [value for value in values if value["state"] == state]
    return {
        "data": values[offset : offset + limit],
        "offset": offset,
        "limit": limit,
        "total": len(values),
    }


@router.get("/budget-events")
async def events(
    request: Request,
    tenant_id: UUID | None = None,
    kind: Literal["warning", "exceeded", "hard_block_started", "reset", "reconciled_adjustment"]
    | None = None,
    period: AwareDatetime | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> dict[str, Any]:
    async with request.app.state.database.sessions() as session:
        rows, total = await BudgetRepository(session).events(tenant_id, kind, period, offset, limit)
    return {
        "data": [event_view(row) for row in rows],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


@router.post("/tenants/{identity}/budget/reconcile")
async def reconcile(identity: UUID, request: Request) -> dict[str, int]:
    admin = service(request)
    tenant = await admin.tenant(identity)
    if tenant.monthly_budget is None:
        raise GatewayError(
            422, "The tenant has no monthly budget configured.", "budget_not_configured"
        )
    return await admin.limits.reconcile(admin.admission(tenant))
