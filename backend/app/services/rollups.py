"""Incremental rollups with an atomic processed-ID ledger and transaction lock."""

import asyncio
import json
import logging
from datetime import datetime, timedelta

from sqlalchemy import text

from app.db.session import SessionFactory
from app.registry.models import ModelRegistry

LATENCY_BUCKETS_MS = (1, 5, 10, 25, 50, 100, 200, 300, 500, 1000, 2500, 5000, 10000, 30000, 60000)
DIMENSIONS = (
    "hour",
    "tenant_id",
    "model_alias",
    "resolved_model",
    "provider",
    "tier",
    "route_engine",
    "cache_status",
    "outcome",
    "cascade_outcome",
)
COUNTERS = (
    "requests",
    "prompt_tokens",
    "completion_tokens",
    "cost",
    "saved_cost",
    "baseline_cost",
    "latency_sum",
    "error_count",
    "quality_pass",
    "quality_evaluated",
    "cache_eligible",
    "cache_hits",
    "escalations",
)


def statement(*, rebuild: bool = False) -> str:
    buckets = ",".join(
        f"count(*) FILTER (WHERE latency_ms <= {bound})" for bound in LATENCY_BUCKETS_MS
    )
    dimensions = ",".join(DIMENSIONS)
    updates = ",".join(f"{name}=usage_rollups_hourly.{name}+excluded.{name}" for name in COUNTERS)
    predicate = (
        "r.created_at >= :hour AND r.created_at < :until"
        if rebuild
        else """
          (CAST(:since AS timestamptz) IS NULL OR r.created_at >= CAST(:since AS timestamptz))
          AND NOT EXISTS (SELECT 1 FROM rollup_processed_logs p WHERE p.request_log_id=r.id)
        """
    )
    limit = "" if rebuild else "LIMIT :batch"
    return f"""
    WITH pending AS (
      SELECT r.* FROM request_logs r
      WHERE {predicate}
      ORDER BY r.created_at,r.id {limit}
    ), marked AS (
      INSERT INTO rollup_processed_logs(request_log_id) SELECT id FROM pending
      ON CONFLICT DO NOTHING RETURNING request_log_id
    ), rows AS (
      SELECT date_trunc('hour',r.created_at) AS hour,r.tenant_id,
        r.requested_model AS model_alias,coalesce(r.resolved_model,'unknown') AS resolved_model,
        coalesce(r.provider,'unknown') AS provider,
        coalesce(r.final_tier,r.routed_tier,'explicit') AS tier,
        coalesce(r.route_engine,'explicit') AS route_engine,
        coalesce(r.cache_status,'skip') AS cache_status,
        CASE WHEN r.http_status=429 THEN 'rate_limited' ELSE r.status END AS outcome,
        coalesce(r.cascade_outcome,'none') AS cascade_outcome,
        r.prompt_tokens,r.completion_tokens,r.cost,coalesce(r.saved_cost,0) AS saved_cost,
        round((r.prompt_tokens*coalesce(price.input,0)
          +r.completion_tokens*coalesce(price.output,0))/1000000,8) AS baseline_cost,
        r.latency_ms,r.status,r.quality_verdict,r.cache_skip_reason,r.cascade_steps
      FROM pending r JOIN marked m ON m.request_log_id=r.id JOIN tenants t ON t.id=r.tenant_id
      LEFT JOIN LATERAL (
        SELECT p.input,p.output FROM jsonb_to_recordset(CAST(:prices AS jsonb))
          AS p(name text,tier integer,input numeric,output numeric)
        WHERE t.allowed_models IS NULL OR p.name=ANY(t.allowed_models)
        ORDER BY p.tier DESC,p.name LIMIT 1
      ) price ON true
    )
    INSERT INTO usage_rollups_hourly({dimensions},{",".join(COUNTERS)},latency_buckets)
    SELECT {dimensions},count(*),sum(prompt_tokens),sum(completion_tokens),sum(cost),
      sum(CASE WHEN cache_status LIKE 'hit%' THEN saved_cost ELSE 0 END),
      sum(baseline_cost),sum(latency_ms),
      count(*) FILTER (WHERE status='error'),
      count(*) FILTER (WHERE quality_verdict='accept'),
      count(*) FILTER (WHERE quality_verdict IN ('accept','reject','uncertain')),
      count(*) FILTER (WHERE cache_status LIKE 'hit%' OR cache_status='miss'),
      count(*) FILTER (WHERE cache_status LIKE 'hit%'),
      count(*) FILTER (WHERE coalesce(cascade_steps,0)>1),
      ARRAY[{buckets},count(*)]::bigint[]
    FROM rows GROUP BY {dimensions}
    ON CONFLICT ({dimensions}) DO UPDATE SET {updates},
      latency_buckets=ARRAY(SELECT usage_rollups_hourly.latency_buckets[i]
        +excluded.latency_buckets[i]
        FROM generate_subscripts(excluded.latency_buckets,1) AS i)
    RETURNING requests
    """


class RollupJob:
    def __init__(self, sessions: SessionFactory, registry: ModelRegistry) -> None:
        self.sessions = sessions
        self.prices = json.dumps(
            [
                {
                    "name": m.name,
                    "tier": {"small": 0, "medium": 1, "powerful": 2}[m.tier],
                    "input": str(m.input_price_per_1m),
                    "output": str(m.output_price_per_1m),
                }
                for m in registry.models
                if m.enabled
            ]
        )

    async def batch(self, since: datetime | None = None, size: int = 10000) -> bool:
        async with self.sessions.begin() as db:
            # Transaction-scoped: release on commit, rollback or process loss.
            acquired = await db.scalar(text("SELECT pg_try_advisory_xact_lock(1100110011)"))
            if not acquired:
                return False
            hour = await db.scalar(
                text("SELECT hour FROM rollup_dirty_hours ORDER BY hour LIMIT 1 FOR UPDATE")
            )
            if hour is not None:
                until = hour + timedelta(hours=1)
                params = {"hour": hour, "until": until, "prices": self.prices}
                await db.execute(text("DELETE FROM usage_rollups_hourly WHERE hour=:hour"), params)
                await db.execute(
                    text("""
                        DELETE FROM rollup_processed_logs p USING request_logs r
                        WHERE p.request_log_id=r.id AND r.created_at>=:hour AND r.created_at<:until
                    """),
                    params,
                )
                await db.execute(text(statement(rebuild=True)), params)
                await db.execute(text("DELETE FROM rollup_dirty_hours WHERE hour=:hour"), params)
                return True
            result = await db.execute(
                text(statement()), {"prices": self.prices, "since": since, "batch": size}
            )
            return result.first() is not None

    async def backfill(self, since: datetime | None = None) -> int:
        batches = 0
        while await self.batch(since):
            batches += 1
        return batches

    async def run(self) -> None:
        while True:
            try:
                await self.backfill()
            except Exception:
                logging.getLogger("gateway").warning("dashboard_rollup_failed")
            await asyncio.sleep(60)
