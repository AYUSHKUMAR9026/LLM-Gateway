"""Administrative analytics and content-free, keyset-paginated request browsing."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime
from sqlalchemy import func, select

from app.core.auth import authenticate_admin
from app.core.errors import GatewayError
from app.db.models import (
    AdminAuditLog,
    DashboardRollupState,
    JudgeCall,
    RequestAttempt,
    RequestCascadeStep,
    RequestLog,
    Tenant,
)
from app.schemas.admin import AttemptView
from app.schemas.dashboard import (
    AnalyticsFilters,
    AnalyticsWindow,
    AuditView,
    BrowserWindow,
    CascadeStepView,
    CursorPage,
    Dimension,
    Distribution,
    DistributionItem,
    JudgeView,
    Metric,
    Overview,
    RequestDetail,
    RequestView,
    Savings,
    SeriesPoint,
    Timeseries,
)
from app.services.dashboard import DEFINITIONS, encode_cursor, groups, metrics, seek, summary

router = APIRouter(prefix="/admin", tags=["Dashboard"], dependencies=[Depends(authenticate_admin)])
Filters = Annotated[AnalyticsFilters, Query()]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100000)]


def window(filters: AnalyticsFilters) -> AnalyticsWindow:
    return AnalyticsWindow(start=filters.start, end=filters.end)


def browser_window(start: datetime | None, end: datetime | None) -> BrowserWindow:
    return BrowserWindow(
        start=start.astimezone(UTC) if start is not None else None,
        end=end.astimezone(UTC) if end is not None else None,
    )


@router.get("/overview")
async def overview(request: Request, filters: Filters) -> Overview:
    """Rollup KPIs and relative deltas; zero previous values have null deltas."""
    previous_filters = filters.model_copy(
        update={
            "start": filters.start - (filters.end - filters.start),
            "end": filters.start,
        }
    )
    async with request.app.state.database.sessions() as db:
        current = await summary(db, filters)
        previous = await summary(db, previous_filters)
        demo_query = select(Tenant.id).where(Tenant.is_demo.is_(True))
        if filters.tenant_id is not None:
            demo_query = demo_query.where(Tenant.id == filters.tenant_id)
        demo = await db.scalar(demo_query.limit(1)) is not None
        completed_at = await db.scalar(select(DashboardRollupState.completed_at))
    deltas = {}
    for field in type(current).model_fields:
        if field == "baseline_price_source":
            continue
        now, before = getattr(current, field), getattr(previous, field)
        deltas[field] = (
            float((now - before) / abs(before) * 100) if now is not None and before else None
        )
    return Overview(
        window=window(filters),
        current=current,
        previous=previous,
        delta_percent=deltas,
        demo_tenants_present=demo,
        rollup_completed_at=completed_at,
    )


@router.get("/savings")
async def savings(request: Request, filters: Filters) -> Savings:
    async with request.app.state.database.sessions() as db:
        values = await summary(db, filters)
    return Savings(window=window(filters), metrics=values, definitions=DEFINITIONS)


@router.get("/timeseries")
async def timeseries(
    request: Request,
    filters: Filters,
    metric: Metric = "requests",
    interval: Literal["hour", "day"] = "hour",
    group_by: Dimension | None = None,
    limit: Limit = 100,
    offset: Offset = 0,
) -> Timeseries:
    async with request.app.state.database.sessions() as db:
        rows = await groups(db, filters, group_by, interval, limit, offset)
    return Timeseries(
        window=window(filters),
        metric=metric,
        interval=interval,
        group_by=group_by,
        data=[
            SeriesPoint(
                time=row["time"],
                group=str(row["group"]) if group_by else None,
                value=getattr(metrics(row), metric),
            )
            for row in rows[:limit]
        ],
        limit=limit,
        offset=offset,
        has_more=len(rows) > limit,
    )


@router.get("/distribution")
async def distribution(
    request: Request,
    filters: Filters,
    by: Dimension = "model",
    limit: Limit = 100,
    offset: Offset = 0,
) -> Distribution:
    async with request.app.state.database.sessions() as db:
        rows = await groups(db, filters, by, None, limit, offset)
    return Distribution(
        window=window(filters),
        by=by,
        data=[
            DistributionItem(group=str(row["group"]), metrics=metrics(row)) for row in rows[:limit]
        ],
        limit=limit,
        offset=offset,
        has_more=len(rows) > limit,
    )


@router.get("/requests")
async def requests(
    request: Request,
    limit: Limit = 50,
    cursor: str | None = None,
    tenant_id: UUID | None = None,
    model: str | None = None,
    provider: str | None = None,
    tier: str | None = None,
    status: Literal["success", "error", "rate_limited"] | None = None,
    cache_status: str | None = None,
    cascade_outcome: str | None = None,
    route_engine: str | None = None,
    error_type: str | None = None,
    min_latency: Annotated[Decimal | None, Query(ge=0)] = None,
    start: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    end: Annotated[AwareDatetime | None, Query(alias="to")] = None,
) -> CursorPage[RequestView]:
    if start is not None and end is not None and start >= end:
        raise GatewayError(400, "from must precede to.", "invalid_time_range")
    # Explicit projection: prompt/response columns never leave PostgreSQL.
    query = select(*(getattr(RequestLog, field) for field in RequestView.model_fields))
    for column, value in (
        (RequestLog.tenant_id, tenant_id),
        (RequestLog.requested_model, model),
        (RequestLog.provider, provider),
        (func.coalesce(RequestLog.final_tier, RequestLog.routed_tier), tier),
        (RequestLog.cache_status, cache_status),
        (RequestLog.cascade_outcome, cascade_outcome),
        (RequestLog.route_engine, route_engine),
        (RequestLog.error_type, error_type),
    ):
        if value is not None:
            query = query.where(column == value)
    if status == "rate_limited":
        query = query.where(RequestLog.http_status == 429)
    elif status is not None:
        query = query.where(RequestLog.status == status)
    if min_latency is not None:
        query = query.where(RequestLog.latency_ms >= min_latency)
    if start is not None:
        query = query.where(RequestLog.created_at >= start)
    if end is not None:
        query = query.where(RequestLog.created_at < end)
    async with request.app.state.database.sessions() as db:
        rows = list((await db.execute(seek(query, RequestLog, cursor).limit(limit + 1))).mappings())
    data = [RequestView.model_validate(row) for row in rows[:limit]]
    return CursorPage(
        data=data,
        limit=limit,
        window=browser_window(start, end),
        next_cursor=encode_cursor(data[-1].created_at, data[-1].id) if len(rows) > limit else None,
    )


@router.get("/requests/{identity}")
async def request_detail(identity: UUID, request: Request) -> RequestDetail:
    return await detail(identity, request)


async def detail(identity: UUID, request: Request, tenant_id: UUID | None = None) -> RequestDetail:
    excluded = {"attempts", "cascade_steps", "judge_calls", "limits_snapshot", "budget_snapshot"}
    query = select(
        *(getattr(RequestLog, name) for name in RequestDetail.model_fields if name not in excluded)
    )
    async with request.app.state.database.sessions() as db:
        if tenant_id is not None:
            query = query.where(RequestLog.tenant_id == tenant_id)
        row = (await db.execute(query.where(RequestLog.id == identity))).mappings().first()
        if row is None:
            raise GatewayError(404, "Request not found.", "not_found")
        attempts = await db.scalars(
            select(RequestAttempt)
            .where(RequestAttempt.request_log_id == identity)
            .order_by(RequestAttempt.attempt_number)
        )
        cascade = await db.scalars(
            select(RequestCascadeStep)
            .where(RequestCascadeStep.request_log_id == identity)
            .order_by(RequestCascadeStep.step_number)
        )
        judges = await db.scalars(
            select(JudgeCall).where(JudgeCall.request_log_id == identity).order_by(JudgeCall.id)
        )
        return RequestDetail(
            **dict(row),
            attempts=[AttemptView.model_validate(a) for a in attempts],
            cascade_steps=[CascadeStepView.model_validate(s) for s in cascade],
            judge_calls=[JudgeView.model_validate(j) for j in judges],
        )


@router.get("/audit")
async def audit(
    request: Request,
    limit: Limit = 50,
    cursor: str | None = None,
    actor: str | None = None,
    actor_type: Literal["session", "token", "customer"] | None = None,
    action: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    tenant_id: UUID | None = None,
    outcome: Literal["success", "error"] | None = None,
    start: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    end: Annotated[AwareDatetime | None, Query(alias="to")] = None,
) -> CursorPage[AuditView]:
    if start is not None and end is not None and start >= end:
        raise GatewayError(400, "from must precede to.", "invalid_time_range")
    query = select(AdminAuditLog)
    for name, value in (
        ("actor", actor),
        ("actor_type", actor_type),
        ("action", action),
        ("target_type", target_type),
        ("target_id", target_id),
        ("tenant_id", tenant_id),
        ("outcome", outcome),
    ):
        if value is not None:
            query = query.where(getattr(AdminAuditLog, name) == value)
    if start is not None:
        query = query.where(AdminAuditLog.created_at >= start)
    if end is not None:
        query = query.where(AdminAuditLog.created_at < end)
    async with request.app.state.database.sessions() as db:
        rows = list(await db.scalars(seek(query, AdminAuditLog, cursor).limit(limit + 1)))
    data = [AuditView.model_validate(row) for row in rows[:limit]]
    return CursorPage(
        data=data,
        limit=limit,
        window=browser_window(start, end),
        next_cursor=encode_cursor(data[-1].created_at, data[-1].id) if len(rows) > limit else None,
    )
