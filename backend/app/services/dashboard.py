"""Dashboard read model. Analytics query rollups; browsing never selects content."""

import base64
import binascii
import json
import math
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import Select, func, literal, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import GatewayError
from app.db.models import AdminAuditLog, RequestLog
from app.db.models import UsageRollupHourly as U
from app.schemas.dashboard import AnalyticsFilters, BaselinePriceSource, Dimension, Metrics
from app.services.rollups import COUNTERS, LATENCY_BUCKETS_MS

DEFINITIONS = {
    "baseline_cost": "Sum of per-request rounded notional cost for final prompt/completion tokens "
    "on the first enabled alias alphabetically at the highest allowed tier. New usage records "
    "retain the priced snapshot; older records use a rollup-time estimate when available.",
    "baseline_coverage": "Fraction of persisted requests with snapshot or legacy pricing. "
    "The price source distinguishes the two. Unpriced requests still contribute actual costs.",
    "cache_saved_cost": "Sum of recorded saved_cost only for hit_exact and hit_semantic hits.",
    "routing_cascade_savings": "baseline_cost - cache_saved_cost - cost; separates cache savings "
    "without double counting. cost includes discarded cascade steps and judge calls. "
    "Negative savings are retained.",
    "total_savings": "cache_saved_cost + routing_cascade_savings = baseline_cost - cost.",
    "savings_percent": "100 * total_savings / baseline_cost; null for a zero baseline.",
    "quality_pass_rate": "Accepted deterministic verdicts / accept, reject and uncertain verdicts.",
    "cache_hit_rate": "Recorded hits / (recorded hits + misses); skips are excluded.",
    "cache_hit_rate_all": "Recorded hits / all logged requests.",
    "escalation_rate": "Requests with more than one cascade step / all logged requests.",
    "error_rate": "Logs with status error / all logged requests, including rejected requests.",
    "latency": "Cumulative histogram interpolation; error is bounded by the containing bucket "
    "width, not a fixed percent. Quantiles in the overflow bucket (>60000ms) are null.",
    "coverage": "Only persisted request logs are counted; admission rejection logging may be "
    "sampled. All time ranges are half-open UTC hour-aligned windows.",
}

DIMENSION_COLUMNS = {
    "model": U.model_alias,
    "provider": U.provider,
    "tier": U.tier,
    "cache_status": U.cache_status,
    "outcome": U.outcome,
    "tenant": U.tenant_id,
    "route_engine": U.route_engine,
}


def filtered(query: Select[Any], filters: AnalyticsFilters) -> Select[Any]:
    query = query.where(U.hour >= filters.start, U.hour < filters.end)
    for field, column in (
        ("tenant_id", U.tenant_id),
        ("model", U.model_alias),
        ("provider", U.provider),
        ("tier", U.tier),
        ("cache_status", U.cache_status),
        ("outcome", U.outcome),
        ("cascade_outcome", U.cascade_outcome),
        ("route_engine", U.route_engine),
    ):
        value = getattr(filters, field)
        if value is not None:
            query = query.where(column == value)
    return query


def aggregate_query(filters: AnalyticsFilters) -> Select[Any]:
    return filtered(
        select(
            *(func.coalesce(func.sum(getattr(U, name)), 0).label(name) for name in COUNTERS),
            *(
                func.coalesce(func.sum(U.latency_buckets[i + 1]), 0).label(f"bucket_{i}")
                for i in range(len(LATENCY_BUCKETS_MS) + 1)
            ),
        ),
        filters,
    )


def ratio(numerator: int | Decimal, denominator: int | Decimal) -> float | None:
    return float(numerator / denominator) if denominator else None


def percentile(buckets: list[int], quantile: float) -> float | None:
    if not buckets[-1]:
        return None
    rank = max(1, math.ceil(buckets[-1] * quantile))
    lower, previous = 0, 0
    for bound, count in zip(LATENCY_BUCKETS_MS, buckets, strict=False):
        if count >= rank:
            return lower + (bound - lower) * (rank - previous) / (count - previous)
        lower, previous = bound, count
    return None


def metrics(row: dict[str, Any]) -> Metrics:
    cost, baseline, saved = (Decimal(row[name]) for name in ("cost", "baseline_cost", "saved_cost"))
    data = {
        name: row[name]
        for name in (
            "requests",
            "prompt_tokens",
            "completion_tokens",
            "cache_hits",
            "cache_eligible",
            "quality_pass",
            "quality_evaluated",
            "escalations",
            "error_count",
        )
    }
    buckets = [int(row[f"bucket_{i}"]) for i in range(len(LATENCY_BUCKETS_MS) + 1)]
    savings_rate = ratio(baseline - cost, baseline)
    snapshots = int(row["baseline_snapshot_requests"])
    estimates = int(row["baseline_estimated_requests"])
    price_source: BaselinePriceSource
    if snapshots:
        price_source = "mixed" if estimates else "request_snapshot"
    else:
        price_source = "rollup_estimate" if estimates else "unavailable"
    return Metrics(
        **data,
        cost=cost,
        baseline_cost=baseline,
        baseline_snapshot_requests=snapshots,
        baseline_estimated_requests=estimates,
        baseline_coverage=ratio(snapshots + estimates, row["requests"]),
        baseline_price_source=price_source,
        cache_saved_cost=saved,
        routing_cascade_savings=baseline - saved - cost,
        total_savings=baseline - cost,
        savings_percent=savings_rate * 100 if savings_rate is not None else None,
        cache_hit_rate=ratio(row["cache_hits"], row["cache_eligible"]),
        cache_hit_rate_all=ratio(row["cache_hits"], row["requests"]),
        quality_pass_rate=ratio(row["quality_pass"], row["quality_evaluated"]),
        escalation_rate=ratio(row["escalations"], row["requests"]),
        error_rate=ratio(row["error_count"], row["requests"]),
        p50_latency_ms=percentile(buckets, 0.5),
        p95_latency_ms=percentile(buckets, 0.95),
        average_latency_ms=ratio(row.get("latency_sum", 0), row["requests"]),
    )


async def summary(db: AsyncSession, filters: AnalyticsFilters) -> Metrics:
    return metrics(dict((await db.execute(aggregate_query(filters))).mappings().one()))


async def groups(
    db: AsyncSession,
    filters: AnalyticsFilters,
    dimension: Dimension | None,
    interval: str | None,
    limit: int,
    offset: int,
) -> list[dict[str, Any]]:
    columns: list[Any] = []
    if interval is not None:
        columns.append(func.date_trunc(interval, U.hour).label("time"))
    if dimension is not None:
        columns.append(DIMENSION_COLUMNS[dimension].label("group"))
    query = aggregate_query(filters).add_columns(*columns).group_by(*columns).order_by(*columns)
    rows = await db.execute(query.limit(limit + 1).offset(offset))
    return [dict(row) for row in rows.mappings()]


def encode_cursor(created: datetime, identity: UUID) -> str:
    return base64.urlsafe_b64encode(
        json.dumps([created.isoformat(), str(identity)]).encode()
    ).decode()


def decode_cursor(value: str) -> tuple[datetime, UUID]:
    try:
        if len(value) > 300:
            raise ValueError("Too long")
        parts = json.loads(base64.b64decode(value, altchars=b"-_", validate=True))
        if (
            not isinstance(parts, list)
            or len(parts) != 2
            or not all(isinstance(p, str) for p in parts)
        ):
            raise ValueError("Invalid shape")
        created, identity = datetime.fromisoformat(parts[0]), UUID(parts[1])
        if created.tzinfo is None:
            raise ValueError("Timezone missing")
        return created, identity
    except (ValueError, TypeError, binascii.Error, OverflowError) as exc:
        raise GatewayError(400, "Invalid pagination cursor.", "invalid_cursor") from exc


def seek(
    query: Select[Any], model: type[RequestLog] | type[AdminAuditLog], cursor: str | None
) -> Select[Any]:
    if cursor is not None:
        created, identity = decode_cursor(cursor)
        query = query.where(
            tuple_(model.created_at, model.id) < tuple_(literal(created), literal(identity))
        )
    return query.order_by(model.created_at.desc(), model.id.desc())
