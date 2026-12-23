"""Isolated million-row dashboard endpoint benchmark; never alters existing tenants.

Uses ASGI transport (includes middleware, auth, SQL, validation and serialization;
excludes TCP). Run alone, after tests, for comparable timings.
"""

import argparse
import asyncio
import json
import os
import platform
import statistics
import sys
import time
from contextlib import AsyncExitStack
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from pydantic import SecretStr
from sqlalchemy import text

from app.core.config import Settings
from app.db.models import Base
from app.db.session import Database
from app.main import create_app
from app.services.dashboard import encode_cursor
from app.services.rollups import RollupJob
from scripts.performance import evidence
from scripts.performance_http import ADMISSION_REDIS, CACHE_REDIS, CONTAINER, DATABASE, serve


def summarize(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    return {
        "p50_ms": statistics.median(ordered),
        "p95_ms": ordered[max(0, int(len(ordered) * 0.95 + 0.999999) - 1)],
        "p99_ms": ordered[max(0, int(len(ordered) * 0.99 + 0.999999) - 1)],
        "samples_ms": values,
    }


async def benchmark(
    rows: int,
    samples: int,
    tenants: int = 1,
    tcp: bool = False,
) -> dict[str, Any]:
    schema = "dashboard_bench_" + uuid4().hex
    defaults = Settings()
    config = Settings(
        database_url=SecretStr(DATABASE) if tcp else defaults.database_url,
        redis_url=SecretStr(ADMISSION_REDIS) if tcp else defaults.redis_url,
        cache_redis_url=SecretStr(CACHE_REDIS) if tcp else defaults.cache_redis_url,
        redis_fail_open=False if tcp else defaults.redis_fail_open,
        app_env="test",
        db_schema=schema,
        admin_token=SecretStr("benchmark-admin-" + uuid4().hex),
        key_hash_secret=SecretStr("benchmark-hash-" + uuid4().hex),
        cache_embedder="fake",
        metrics_enabled=False,
        log_level="WARNING",
        access_log_sample_rate=0,
        openai_api_key=None,
        groq_api_key=None,
        gemini_api_key=None,
    )
    database = Database(config.model_copy(update={"db_command_timeout": 300}))
    # Fixed positions and dates make fixture distribution reproducible across sizes.
    identities = [(uuid4(), uuid4()) for _ in range(tenants)]
    tenant = identities[0][0]
    end = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(days=14)
    try:
        async with database.engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            await connection.run_sync(Base.metadata.create_all)
            await connection.execute(
                text("""
                CREATE TABLE benchmark_identities(
                    position int PRIMARY KEY, tenant_id uuid NOT NULL, key_id uuid NOT NULL
                )
            """)
            )
            await connection.execute(
                text("INSERT INTO benchmark_identities VALUES (:position, :tenant, :key)"),
                [
                    {"position": i, "tenant": identity, "key": key}
                    for i, (identity, key) in enumerate(identities)
                ],
            )
            await connection.execute(
                text(
                    "INSERT INTO tenants(id,name,slug) "
                    "SELECT tenant_id,'Synthetic benchmark','demo-benchmark-'||position "
                    "FROM benchmark_identities"
                ),
            )
            await connection.execute(
                text("""
                INSERT INTO api_keys(id,tenant_id,name,key_prefix,key_hash)
                SELECT key_id,tenant_id,'Synthetic, no usable credential',
                    substr(md5(position::text),1,8),md5(key_id::text)||md5(tenant_id::text)
                FROM benchmark_identities
            """),
            )
            began = time.perf_counter()
            await connection.execute(
                text("""
                INSERT INTO request_logs(id,tenant_id,api_key_id,created_at,requested_model,
                    resolved_model,provider,status,http_status,prompt_tokens,completion_tokens,
                    total_tokens,usage_estimated,input_price_per_million,output_price_per_million,
                    baseline_cost,baseline_snapshotted,cost,latency_ms,stream,
                    cache_status,saved_cost,routed_tier,route_engine,
                    quality_verdict,cascade_steps)
                SELECT md5('dashboard-benchmark:'||i::text)::uuid,b.tenant_id,b.key_id,
                    CAST(:start AS timestamptz)+((i::bigint*547) % 1209600)*interval '1 second',
                    CASE WHEN i%3=0 THEN 'auto' ELSE 'mock-echo' END,
                    'mock-echo', CASE WHEN i%5=0 THEN 'openai' WHEN i%7=0 THEN 'gemini'
                         WHEN i%11=0 THEN 'groq' ELSE 'mock' END,
                    CASE WHEN i%100=0 THEN 'error' ELSE 'success' END,
                    CASE WHEN i%100=0 THEN 429 ELSE 200 END,
                    200+(i%500),50+(i%100),250+(i%500)+(i%100),false,1,2,
                    CASE WHEN i%17=0 THEN NULL ELSE 0.002 END,i%17<>0,
                    CASE WHEN i%10<3 THEN 0 ELSE 0.001 END,
                    10+(i%2000),i%11=0,
                    CASE WHEN i%10<3 THEN 'hit_exact' ELSE 'miss' END,
                    CASE WHEN i%10<3 THEN 0.001 ELSE 0 END,
                    CASE WHEN i%10=9 THEN 'medium' ELSE 'small' END,'rules',
                    CASE WHEN i%4=0 THEN 'accept' WHEN i%4=1 THEN 'reject' ELSE NULL END,
                    CASE WHEN i%10=9 THEN 2 ELSE 1 END
                FROM generate_series(1,:rows) i
                JOIN benchmark_identities b ON b.position=((i::bigint*67+i/:tenants) % :tenants)
            """),
                {"start": start, "rows": rows, "tenants": tenants},
            )
            await connection.execute(
                text("""
                INSERT INTO admin_audit_log(id,actor,actor_type,action,target_type,tenant_id,
                    request_id,created_at,outcome)
                SELECT md5('fixture-audit:'||i::text)::uuid,'synthetic','token','tenant_update',
                    'tenant',b.tenant_id,'fixture-'||i::text,
                    CAST(:start AS timestamptz)+i*interval '10 minutes','success'
                FROM generate_series(1,:events) i
                JOIN benchmark_identities b ON b.position=i % :tenants
            """),
                {"start": start, "events": rows // 1000, "tenants": tenants},
            )
            await connection.execute(
                text("""
                INSERT INTO request_attempts(id,request_log_id,attempt_number,provider,
                    upstream_model,status,http_status,latency_ms,created_at)
                SELECT md5('fixture-attempt:'||id::text)::uuid,id,1,provider,
                    COALESCE(upstream_model, 'mock-model'),status,http_status,latency_ms,created_at
                FROM request_logs WHERE cache_status='miss'
                ORDER BY created_at,id LIMIT :count
            """),
                {"count": rows // 20},
            )
            seed_seconds = time.perf_counter() - began
        app = create_app(config)
        async with AsyncExitStack() as stack:
            if tcp:
                address = await stack.enter_async_context(serve(app))
            else:
                await stack.enter_async_context(app.router.lifespan_context(app))
                address = "http://benchmark"
            job = RollupJob(database.sessions, app.state.gateway.models)
            began = time.perf_counter()
            batches = await job.backfill()
            rollup_seconds = time.perf_counter() - began
            async with database.sessions.begin() as db:
                await db.execute(text("ANALYZE request_logs"))
                await db.execute(text("ANALYZE usage_rollups_hourly"))
                raw = dict(
                    (
                        await db.execute(
                            text("""
                    SELECT count(*) requests,sum(prompt_tokens) prompt_tokens,
                        sum(completion_tokens) completion_tokens,sum(cost) cost FROM request_logs
                """)
                        )
                    )
                    .mappings()
                    .one()
                )
                rolled = dict(
                    (
                        await db.execute(
                            text("""
                    SELECT sum(requests) requests,sum(prompt_tokens) prompt_tokens,
                        sum(completion_tokens) completion_tokens,sum(cost) cost
                    FROM usage_rollups_hourly
                """)
                        )
                    )
                    .mappings()
                    .one()
                )
                assert raw == rolled, (raw, rolled)
                deep = (
                    await db.execute(
                        text("""
                    SELECT created_at,id FROM request_logs ORDER BY created_at DESC,id DESC
                    OFFSET :depth LIMIT 1
                """),
                        {"depth": int(rows * 0.9)},
                    )
                ).one()
                count_rollups = await db.scalar(text("SELECT count(*) FROM usage_rollups_hourly"))
                postgres = await db.scalar(text("SHOW server_version"))
                plan_statements = {
                    "tenant_cursor": """
                        SELECT id, created_at FROM request_logs WHERE tenant_id=:tenant
                          AND (created_at,id)<(:created,:id)
                        ORDER BY created_at DESC,id DESC LIMIT 50
                    """,
                    "overview_scope": """
                        SELECT sum(cost),sum(requests) FROM usage_rollups_hourly
                        WHERE tenant_id=:tenant AND hour>=:start AND hour<:end
                    """,
                }
                query_plans = {}
                for name, statement in plan_statements.items():
                    query_plans[name] = await db.scalar(
                        text("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + statement),
                        {
                            "tenant": tenant,
                            "created": deep.created_at,
                            "id": deep.id,
                            "start": start,
                            "end": end,
                        },
                    )
            params = {"from": start.isoformat(), "to": end.isoformat()}
            endpoints: dict[str, tuple[str, dict[str, Any]]] = {
                name: (f"/admin/{name}", dict(params))
                for name in ("overview", "timeseries", "distribution", "savings")
            }
            endpoints["requests_first"] = ("/admin/requests", {"limit": 50})
            endpoints["requests_deep"] = (
                "/admin/requests",
                {
                    "limit": 50,
                    "cursor": encode_cursor(deep.created_at, deep.id),
                },
            )
            endpoints["audit"] = ("/admin/audit", {"limit": 50})
            endpoints["provider_health"] = ("/admin/deployments", {})
            endpoints["tenant_summary"] = (f"/admin/tenants/{tenant}", {})
            for name in (
                "overview",
                "timeseries",
                "distribution",
                "savings",
                "requests_first",
                "audit",
            ):
                path, query = endpoints[name]
                endpoints[name + "_tenant"] = (path, {**query, "tenant_id": str(tenant)})
            results = {}

            async def sample_http(client: httpx.AsyncClient) -> None:
                for name, (path, query) in endpoints.items():
                    values = []
                    for i in range(samples + 5):
                        began = time.perf_counter()
                        response = await client.get(path, params=query)
                        elapsed = (time.perf_counter() - began) * 1000
                        response.raise_for_status()
                        if i >= 5:
                            values.append(elapsed)
                    results[name] = summarize(values)

            headers = {"Authorization": "Bearer " + config.admin_token.get_secret_value()}
            async with httpx.AsyncClient(
                transport=None if tcp else httpx.ASGITransport(app=app),
                base_url=address,
                headers=headers,
                trust_env=False,
            ) as client:
                await sample_http(client)
            # Measure a fixed 100-row late insertion into the same population.
            async with database.sessions.begin() as db:
                await db.execute(
                    text("""
                    WITH sample AS MATERIALIZED (
                        SELECT * FROM request_logs ORDER BY created_at,id LIMIT 100
                    )
                    INSERT INTO request_logs SELECT (jsonb_populate_record(NULL::request_logs,
                        to_jsonb(r)||jsonb_build_object('id',md5(r.id::text||'-late')::uuid))).*
                    FROM sample r
                """)
                )
            began = time.perf_counter()
            await job.backfill()
            incremental_seconds = time.perf_counter() - began
            began = time.perf_counter()
            assert await job.backfill() == 0
            idle_seconds = time.perf_counter() - began
            report = (
                evidence(
                    "database-scaling",
                    "B" if CONTAINER else "A",
                    {
                        "rows": rows,
                        "tenants": tenants,
                        "concurrency": 1,
                        "warmup_requests_per_endpoint": 5,
                        "requests_per_endpoint": samples,
                    },
                )
                if tcp
                else {}
            )
            if tcp and CONTAINER:
                report["commit"] = os.environ["PERFORMANCE_COMMIT"]
                report["tracked_tree_clean"] = os.environ.get("PERFORMANCE_TREE_CLEAN") == "1"
            return {
                **report,
                "captured_at": datetime.now(UTC).isoformat(),
                "platform": platform.platform(),
                "python": platform.python_version(),
                "postgres": postgres,
                "transport": "HTTP TCP" if tcp else "ASGI in-process; PostgreSQL over TCP",
                "rows": rows,
                "fixture_dimensions": {
                    "tenants": tenants,
                    "model_aliases": 2,
                    "providers": 4,
                    "audit_rows": rows // 1000,
                    "attempt_rows": rows // 20,
                },
                "query_plans": query_plans,
                "rollup_rows": count_rollups,
                "samples_per_endpoint": samples,
                "seed_seconds": seed_seconds,
                "rollup_seconds": rollup_seconds,
                "rollup_batches": batches,
                "incremental_100_rows_seconds": incremental_seconds,
                "idempotent_noop_seconds": idle_seconds,
                "raw_aggregate": {
                    k: format(v, "f") if isinstance(v, Decimal) else str(v) for k, v in raw.items()
                },
                "rollup_aggregate": {
                    k: format(v, "f") if isinstance(v, Decimal) else str(v)
                    for k, v in rolled.items()
                },
                "requests_deep_position": int(rows * 0.9),
                "endpoints": results,
                "limitations": [
                    "Serial samples and synthetic traffic; no concurrent writes during sampling.",
                ],
            }
    finally:
        # Only this invocation's literal, locally generated schema is removed.
        assert schema.startswith("dashboard_bench_") and len(schema) == 48
        async with database.engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1000000)
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--tenants", type=int, default=1, choices=range(1, 101), metavar="COUNT")
    parser.add_argument(
        "--tcp", action="store_true", help="Use the isolated Phase 12B fixture and HTTP TCP"
    )
    parser.add_argument(
        "--output", type=Path, default=Path("eval/reports/dashboard/aggregation.json")
    )
    args = parser.parse_args()
    if not 100 <= args.rows <= 1000000 or not 10 <= args.samples <= 1000:
        parser.error("rows must be 100–1000000; samples must be 10–1000")
    result = asyncio.run(benchmark(args.rows, args.samples, args.tenants, args.tcp))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Saved {args.output}")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    main()
