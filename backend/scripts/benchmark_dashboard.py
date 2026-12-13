"""Isolated million-row dashboard endpoint benchmark; never alters existing tenants.

Uses ASGI transport (includes middleware, auth, SQL, validation and serialization;
excludes TCP). Run alone, after tests, for comparable timings.
"""

import argparse
import asyncio
import json
import platform
import statistics
import sys
import time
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


def summarize(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    return {
        "p50_ms": statistics.median(ordered),
        "p95_ms": ordered[max(0, int(len(ordered) * 0.95 + 0.999999) - 1)],
        "p99_ms": ordered[max(0, int(len(ordered) * 0.99 + 0.999999) - 1)],
        "samples_ms": values,
    }


async def benchmark(rows: int, samples: int) -> dict[str, Any]:
    schema = "dashboard_bench_" + uuid4().hex
    config = Settings(
        app_env="test",
        db_schema=schema,
        admin_token=SecretStr("benchmark-admin-" + uuid4().hex),
        key_hash_secret=SecretStr("benchmark-hash-" + uuid4().hex),
        cache_embedder="fake",
        metrics_enabled=False,
        log_level="WARNING",
        access_log_sample_rate=0,
        db_command_timeout=300,
    )
    database = Database(config)
    tenant, key = uuid4(), uuid4()
    end = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    start = end - timedelta(days=14)
    try:
        async with database.engine.begin() as db:
            await db.execute(text(f'CREATE SCHEMA "{schema}"'))
            await db.run_sync(Base.metadata.create_all)
            await db.execute(
                text(
                    "INSERT INTO tenants(id,name,slug) "
                    "VALUES (:id,'Synthetic benchmark','demo-benchmark')"
                ),
                {"id": tenant},
            )
            await db.execute(
                text("""
                INSERT INTO api_keys(id,tenant_id,name,key_prefix,key_hash)
                VALUES (:id,:tenant,'Synthetic, no usable credential','benchkey',repeat('0',64))
            """),
                {"id": key, "tenant": tenant},
            )
            began = time.perf_counter()
            await db.execute(
                text("""
                INSERT INTO request_logs(id,tenant_id,api_key_id,created_at,requested_model,
                    resolved_model,provider,status,http_status,prompt_tokens,completion_tokens,
                    total_tokens,usage_estimated,input_price_per_million,output_price_per_million,
                    cost,latency_ms,stream,cache_status,saved_cost,routed_tier,route_engine,
                    quality_verdict,cascade_steps)
                SELECT md5('dashboard-benchmark:'||i::text)::uuid,:tenant,:key,
                    CAST(:start AS timestamptz)+(i%1209600)*interval '1 second',
                    CASE WHEN i%3=0 THEN 'auto' ELSE 'mock-echo' END,
                    'mock-echo','mock',CASE WHEN i%100=0 THEN 'error' ELSE 'success' END,
                    CASE WHEN i%100=0 THEN 429 ELSE 200 END,
                    200+(i%500),50+(i%100),250+(i%500)+(i%100),false,1,2,
                    CASE WHEN i%10<3 THEN 0 ELSE 0.001 END,
                    10+(i%2000),false,
                    CASE WHEN i%10<3 THEN 'hit_exact' ELSE 'miss' END,
                    CASE WHEN i%10<3 THEN 0.001 ELSE 0 END,
                    CASE WHEN i%10=9 THEN 'medium' ELSE 'small' END,'rules',
                    CASE WHEN i%4=0 THEN 'accept' WHEN i%4=1 THEN 'reject' ELSE NULL END,
                    CASE WHEN i%10=9 THEN 2 ELSE 1 END
                FROM generate_series(1,:rows) i
            """),
                {"tenant": tenant, "key": key, "start": start, "rows": rows},
            )
            seed_seconds = time.perf_counter() - began
        app = create_app(config)
        async with app.router.lifespan_context(app):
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
            results = {}
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://benchmark",
                headers={"Authorization": "Bearer " + config.admin_token.get_secret_value()},
            ) as client:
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
            return {
                "captured_at": datetime.now(UTC).isoformat(),
                "platform": platform.platform(),
                "python": platform.python_version(),
                "postgres": postgres,
                "transport": "ASGI in-process; PostgreSQL over TCP; excludes HTTP TCP overhead",
                "rows": rows,
                "fixture_dimensions": {"tenants": 1, "model_aliases": 2, "providers": 1},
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
                    "No concurrent workload; ASGI transport; synthetic uniform traffic.",
                    "Not the paired proxy-impact benchmark or Compose e2e qualification.",
                ],
            }
    finally:
        # Only this invocation's literal, locally generated schema is removed.
        assert schema.startswith("dashboard_bench_") and len(schema) == 48
        async with database.engine.begin() as db:
            await db.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=1000000)
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument(
        "--output", type=Path, default=Path("eval/reports/dashboard/aggregation.json")
    )
    args = parser.parse_args()
    if not 100 <= args.rows <= 1000000 or not 10 <= args.samples <= 1000:
        parser.error("rows must be 100–1000000; samples must be 10–1000")
    result = asyncio.run(benchmark(args.rows, args.samples))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Saved {args.output}")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    main()
