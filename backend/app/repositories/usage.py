from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

from sqlalchemy import Float, Table, case, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import JudgeCall, RequestAttempt, RequestCascadeStep, RequestLog

GroupBy = Literal["day", "model", "provider", "tenant", "deployment"]


class UsageRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def insert(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        # First occurrence wins, including duplicates within this batch.
        unique = {record["id"]: record for record in reversed(records)}
        rows = [
            {
                k: v
                for k, v in row.items()
                if k not in ("attempt_rows", "cascade_rows", "judge_rows", "baseline_inputs")
            }
            for row in unique.values()
        ]
        inserted = set(
            await self.session.scalars(
                insert(cast(Table, RequestLog.__table__))
                .on_conflict_do_nothing(index_elements=["id"])
                .returning(RequestLog.id),
                rows,
            )
        )
        attempts = [
            dict(attempt, request_log_id=key)
            for key, record in unique.items()
            if key in inserted
            for attempt in record.get("attempt_rows", [])
        ]
        if attempts:
            await self.session.execute(insert(cast(Table, RequestAttempt.__table__)), attempts)
        for name, model in (("cascade_rows", RequestCascadeStep), ("judge_rows", JudgeCall)):
            children = [
                {**{k: v for k, v in row.items() if not k.startswith("_")}, "request_log_id": key}
                for key, record in unique.items()
                if key in inserted
                for row in record.get(name, [])
            ]
            if children:
                await self.session.execute(insert(cast(Table, model.__table__)), children)

    async def attempts(self, request_id: UUID) -> list[RequestAttempt]:
        return list(
            await self.session.scalars(
                select(RequestAttempt)
                .where(RequestAttempt.request_log_id == request_id)
                .order_by(RequestAttempt.attempt_number)
            )
        )

    async def aggregate(
        self,
        group_by: GroupBy,
        tenant_id: UUID | None,
        model: str | None,
        provider: str | None,
        start: datetime | None,
        end: datetime | None,
        offset: int,
        limit: int,
    ) -> tuple[list[dict[str, Any]], int]:
        group = {
            "day": func.date_trunc("day", RequestLog.created_at),
            "model": RequestLog.resolved_model,
            "provider": RequestLog.provider,
            "tenant": RequestLog.tenant_id,
            "deployment": RequestLog.deployment_id,
        }[group_by]
        query = select(
            group.label("group"),
            func.count().label("requests"),
            func.sum(case((RequestLog.status == "success", 1), else_=0)).label("success_count"),
            func.sum(case((RequestLog.status == "error", 1), else_=0)).label("error_count"),
            func.sum(case((RequestLog.error_type == "rate_limited", 1), else_=0)).label(
                "rate_limited_count"
            ),
            func.sum(RequestLog.prompt_tokens).label("prompt_tokens"),
            func.sum(RequestLog.completion_tokens).label("completion_tokens"),
            func.sum(RequestLog.total_tokens).label("total_tokens"),
            func.sum(RequestLog.cost).label("total_cost"),
            func.avg(
                case((RequestLog.cache_status.in_(("hit_exact", "hit_semantic")), 1.0), else_=0.0)
            ).label("cache_hit_rate"),
            func.coalesce(func.sum(RequestLog.saved_cost), 0).label("saved_cost"),
            func.avg(case((RequestLog.fallback_used, 1.0), else_=0.0)).label("fallback_rate"),
            func.avg(RequestLog.attempts).label("avg_attempts"),
            func.avg(RequestLog.latency_ms).label("avg_latency_ms"),
            func.percentile_cont(0.95)
            .within_group(RequestLog.latency_ms.cast(Float))
            .label("p95_latency_ms"),
        ).group_by(group)
        for column, value in (
            (RequestLog.tenant_id, tenant_id),
            (RequestLog.resolved_model, model),
            (RequestLog.provider, provider),
        ):
            if value is not None:
                query = query.where(column == value)
        if start is not None:
            query = query.where(RequestLog.created_at >= start)
        if end is not None:
            query = query.where(RequestLog.created_at < end)
        total = await self.session.scalar(select(func.count()).select_from(query.subquery()))
        rows = (
            await self.session.execute(query.order_by(group).offset(offset).limit(limit))
        ).mappings()
        return [dict(row) for row in rows], total or 0
