from datetime import datetime
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

from sqlalchemy import Table, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BudgetEvent, JudgeCall, RequestLog, Tenant


class BudgetRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def has_request(self, request_id: UUID) -> bool:
        return (
            await self.session.scalar(
                select(RequestLog.id)
                .where(RequestLog.id == request_id)
                .union_all(select(JudgeCall.id).where(JudgeCall.id == request_id))
                .limit(1)
            )
            is not None
        )

    async def spend(self, tenant_id: UUID, start: datetime, end: datetime) -> Decimal:
        value = await self.session.scalar(
            select(func.coalesce(func.sum(RequestLog.cost), 0)).where(
                RequestLog.tenant_id == tenant_id,
                RequestLog.created_at >= start,
                RequestLog.created_at < end,
            )
        )
        return Decimal(value or 0)

    async def tenants(self) -> list[Tenant]:
        return list(
            await self.session.scalars(
                select(Tenant).where(Tenant.monthly_budget.is_not(None)).order_by(Tenant.id)
            )
        )

    async def event(self, **values: Any) -> bool:
        result = await self.session.scalar(
            insert(cast(Table, BudgetEvent.__table__))
            .values(**values)
            .on_conflict_do_nothing(constraint="uq_budget_event")
            .returning(BudgetEvent.id)
        )
        return result is not None

    async def events(
        self,
        tenant_id: UUID | None = None,
        kind: str | None = None,
        period: datetime | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[list[BudgetEvent], int]:
        query = select(BudgetEvent)
        if tenant_id is not None:
            query = query.where(BudgetEvent.tenant_id == tenant_id)
        if kind is not None:
            query = query.where(BudgetEvent.kind == kind)
        if period is not None:
            query = query.where(BudgetEvent.period_start == period)
        total = await self.session.scalar(select(func.count()).select_from(query.subquery()))
        rows = await self.session.scalars(
            query.order_by(BudgetEvent.created_at.desc(), BudgetEvent.id)
            .offset(offset)
            .limit(limit)
        )
        return list(rows), total or 0
