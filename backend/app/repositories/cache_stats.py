"""Aggregate cache metadata only; cached content is never exposed by the admin API."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CacheEntry, RequestLog


async def statistics(
    session: AsyncSession,
    tenant: UUID | None,
    model: str | None,
    start: datetime | None,
    end: datetime | None,
    group_by: Literal["day", "model", "tenant"],
) -> dict[str, Any]:
    group = {
        "day": func.date_trunc("day", RequestLog.created_at),
        "model": RequestLog.requested_model,
        "tenant": RequestLog.tenant_id,
    }[group_by]
    hit = RequestLog.cache_status.in_(("hit_exact", "hit_semantic"))
    query = select(
        group.label("group"),
        func.count().label("requests"),
        *[
            func.sum(case((RequestLog.cache_status == status, 1), else_=0)).label(name)
            for status, name in (
                ("hit_exact", "exact_hits"),
                ("hit_semantic", "semantic_hits"),
                ("miss", "misses"),
                ("skipped", "skips"),
                ("bypass", "bypasses"),
            )
        ],
        func.avg(case((hit, 1.0), else_=0.0)).label("hit_rate"),
        func.coalesce(func.sum(RequestLog.saved_cost), 0).label("saved_cost"),
        func.coalesce(func.sum(RequestLog.saved_tokens), 0).label("saved_tokens"),
        func.avg(RequestLog.cache_similarity).filter(hit).label("average_hit_similarity"),
    )
    conditions = []
    if tenant is not None:
        conditions.append(RequestLog.tenant_id == tenant)
    if model is not None:
        conditions.append(RequestLog.requested_model == model)
    if start is not None:
        conditions.append(RequestLog.created_at >= start)
    if end is not None:
        conditions.append(RequestLog.created_at < end)
    rows = (
        await session.execute(query.where(*conditions).group_by(group).order_by(group))
    ).mappings()
    data = [{**row, "group": str(row["group"])} for row in rows]
    reasons = (
        await session.execute(
            select(RequestLog.cache_skip_reason, func.count())
            .where(*conditions, RequestLog.cache_skip_reason.is_not(None))
            .group_by(RequestLog.cache_skip_reason)
        )
    ).all()
    write_outcomes = (
        await session.execute(
            select(RequestLog.cache_write_status, func.count())
            .where(*conditions, RequestLog.cache_write_status.is_not(None))
            .group_by(RequestLog.cache_write_status)
        )
    ).all()
    entries = select(
        func.count().label("entry_count"),
        func.coalesce(func.sum(CacheEntry.size_bytes), 0).label("total_size_bytes"),
    )
    if tenant is not None:
        entries = entries.where(CacheEntry.tenant_id == tenant)
    if model is not None:
        entries = entries.where(CacheEntry.model_alias == model)
    if start is not None:
        entries = entries.where(CacheEntry.created_at >= start)
    if end is not None:
        entries = entries.where(CacheEntry.created_at < end)
    counts = (
        (await session.execute(entries.where(CacheEntry.expires_at > func.now()))).mappings().one()
    )
    shadow_rows = (
        await session.execute(
            select(
                RequestLog.shadow_outcome,
                func.count(),
                func.coalesce(func.sum(RequestLog.shadow_saved_cost), 0),
            )
            .where(*conditions, RequestLog.shadow_outcome.is_not(None))
            .group_by(RequestLog.shadow_outcome)
        )
    ).all()
    shadow_total = sum(row[1] for row in shadow_rows)
    shadow_hits = sum(row[1] for row in shadow_rows if row[0] == "would_hit")
    return {
        "data": data,
        "skips_by_reason": {str(row[0]): row[1] for row in reasons},
        "storage_outcomes": {str(row[0]): row[1] for row in write_outcomes},
        "semantic_storage": dict(counts),
        "shadow": {
            "outcomes": {str(row[0]): row[1] for row in shadow_rows},
            "evaluated": shadow_total,
            "would_hits": shadow_hits,
            "would_hit_rate": shadow_hits / shadow_total if shadow_total else 0,
            "estimated_saved_cost": sum(row[2] for row in shadow_rows),
        },
    }
