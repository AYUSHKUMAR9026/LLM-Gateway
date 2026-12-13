import asyncio
from decimal import Decimal
from typing import cast

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from test_admin_auth import run

from app.db.models import RequestLog, RollupProcessedLog, UsageRollupHourly
from app.services.rollups import RollupJob


def test_rollups_match_logs_idempotent_and_concurrent(
    client: TestClient, auth: dict[str, str]
) -> None:
    for _ in range(3):
        assert (
            client.post(
                "/v1/chat/completions",
                headers=auth,
                json={
                    "model": "mock-echo",
                    "messages": [{"role": "user", "content": "rollup"}],
                },
            ).status_code
            == 200
        )
    app = cast(FastAPI, client.app)
    assert client.portal is not None
    client.portal.call(app.state.usage_logger.flush)

    async def check() -> None:
        job = RollupJob(app.state.database.sessions, app.state.gateway.models)
        await asyncio.gather(job.backfill(), job.backfill())
        assert await job.backfill() == 0
        async with app.state.database.sessions() as db:
            raw = (
                await db.execute(
                    select(
                        func.count(),
                        func.sum(RequestLog.prompt_tokens),
                        func.sum(RequestLog.completion_tokens),
                        func.sum(RequestLog.cost),
                    ).select_from(RequestLog)
                )
            ).one()
            rolled = (
                await db.execute(
                    select(
                        func.sum(UsageRollupHourly.requests),
                        func.sum(UsageRollupHourly.prompt_tokens),
                        func.sum(UsageRollupHourly.completion_tokens),
                        func.sum(UsageRollupHourly.cost),
                    )
                )
            ).one()
            assert tuple(raw) == tuple(rolled)
            assert raw[0] == 3
            assert await db.scalar(select(func.count()).select_from(RollupProcessedLog)) == 3
            bucket_rows = list(await db.scalars(select(UsageRollupHourly)))
            assert sum(row.latency_buckets[-1] for row in bucket_rows) == 3
            assert all(row.baseline_cost >= Decimal(0) for row in bucket_rows)

    run(client, check())
