import asyncio
import importlib.util
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, patch

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.exc import ProgrammingError
from test_admin_auth import run

from app.core.config import Settings
from app.db.models import (
    DashboardRollupState,
    RequestAttempt,
    RequestLog,
    RollupDirtyHour,
    RollupProcessedLog,
    Tenant,
    UsageRollupHourly,
)
from app.main import create_app
from app.services.rollups import RollupJob


async def install_triggers(client: TestClient) -> None:
    app = cast(FastAPI, client.app)
    path = Path(__file__).parents[1] / "alembic/versions/0013_rollup_reconciliation.py"
    spec = importlib.util.spec_from_file_location("rollup_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    async with app.state.database.engine.begin() as db:
        await db.execute(text("DROP TABLE rollup_dirty_hours"))

        def upgrade(connection: Connection) -> None:
            with Operations.context(MigrationContext.configure(connection)):
                module.upgrade()

        await db.run_sync(upgrade)


def test_rebuild_racing_writer_keeps_dirty_notification(
    client: TestClient, auth: dict[str, str]
) -> None:
    request(client, auth)

    async def check() -> None:
        await install_triggers(client)
        app = cast(FastAPI, client.app)
        job = RollupJob(app.state.database.sessions, app.state.gateway.models)
        await job.backfill()
        async with app.state.database.sessions.begin() as db:
            await db.execute(update(RequestLog).values(quality_verdict="uncertain"))

        async def writer() -> None:
            async with app.state.database.sessions.begin() as db:
                await db.execute(update(RequestLog).values(quality_verdict="accept"))

        async with app.state.database.sessions.begin() as db:
            await db.execute(text("SELECT hour FROM rollup_dirty_hours FOR UPDATE"))
            task = asyncio.create_task(writer())
            try:
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(asyncio.shield(task), 0.1)
                await db.execute(delete(RollupDirtyHour))
            except BaseException:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise
        await asyncio.wait_for(task, 5)
        assert await job.backfill() == 1
        async with app.state.database.sessions() as db:
            assert await db.scalar(select(func.sum(UsageRollupHourly.quality_pass))) == 1

    run(client, check())


def test_dirty_hours_are_utc_for_external_writers(client: TestClient, auth: dict[str, str]) -> None:
    request(client, auth)

    async def check() -> None:
        await install_triggers(client)
        app = cast(FastAPI, client.app)
        job = RollupJob(app.state.database.sessions, app.state.gateway.models)
        await job.backfill()
        async with app.state.database.sessions.begin() as db:
            await db.execute(text("SET LOCAL TIME ZONE 'Asia/Kolkata'"))
            await db.execute(update(RequestLog).values(quality_verdict="accept"))
        async with app.state.database.sessions() as db:
            hour = await db.scalar(select(RollupDirtyHour.hour))
            assert hour is not None and hour.minute == 0
        assert await job.backfill() == 1
        async with app.state.database.sessions() as db:
            assert await db.scalar(select(func.sum(UsageRollupHourly.quality_pass))) == 1

    run(client, check())


@pytest.mark.parametrize("failure", [False, True])
def test_worker_loop_recovers_and_cancels(client: TestClient, failure: bool) -> None:
    async def check() -> None:
        app = cast(FastAPI, client.app)
        job = RollupJob(app.state.database.sessions, app.state.gateway.models)
        backfill = AsyncMock(side_effect=RuntimeError("unavailable") if failure else None)
        with (
            patch.object(job, "backfill", backfill),
            patch("app.services.rollups.asyncio.sleep", side_effect=asyncio.CancelledError),
            pytest.raises(asyncio.CancelledError),
        ):
            await job.run()
        backfill.assert_awaited_once()

    run(client, check())


def test_periodic_rollup_worker_runs_in_api_lifespan(settings: Settings) -> None:
    settings.dashboard_rollup_interval_seconds = 1
    app = create_app(settings)

    async def wait_for_completion() -> None:
        async with asyncio.timeout(5):
            while True:
                async with app.state.database.sessions() as db:
                    completed = await db.scalar(select(DashboardRollupState.completed_at))
                if completed is not None:
                    return
                await asyncio.sleep(0.02)

    with TestClient(app) as client:
        run(client, wait_for_completion())


def request(client: TestClient, auth: dict[str, str]) -> None:
    assert (
        client.post(
            "/v1/chat/completions",
            headers=auth,
            json={"model": "mock-echo", "messages": [{"role": "user", "content": "rollup"}]},
        ).status_code
        == 200
    )
    assert client.portal is not None
    client.portal.call(cast(FastAPI, client.app).state.usage_logger.flush)


def test_reconcile_updated_moved_and_deleted_logs(client: TestClient, auth: dict[str, str]) -> None:
    request(client, auth)

    async def check() -> None:
        await install_triggers(client)
        app = cast(FastAPI, client.app)
        job = RollupJob(app.state.database.sessions, app.state.gateway.models)
        assert await job.backfill() == 1
        async with app.state.database.sessions.begin() as db:
            row = (await db.scalars(select(RequestLog))).one()
            identity, created = row.id, row.created_at
            snapshot = row.baseline_cost
            assert row.baseline_snapshotted and snapshot is not None and snapshot > 0
            await db.execute(
                update(Tenant).where(Tenant.id == row.tenant_id).values(allowed_models=[])
            )
            row.quality_verdict = "accept"
            row.cost = Decimal("1.23456789")
        assert await job.backfill() == 1
        async with app.state.database.sessions() as db:
            rolled = (await db.scalars(select(UsageRollupHourly))).one()
            assert rolled.cost == Decimal("1.23456789")
            assert rolled.baseline_cost == snapshot
            assert rolled.baseline_snapshot_requests == 1
            assert rolled.quality_pass == rolled.quality_evaluated == 1
            assert await db.scalar(select(func.count()).select_from(RollupDirtyHour)) == 0
        async with app.state.database.sessions.begin() as db:
            await db.execute(
                update(RequestLog)
                .where(RequestLog.id == identity)
                .values(created_at=created + timedelta(hours=2))
            )
        assert await job.backfill() == 2
        async with app.state.database.sessions() as db:
            rolled = (await db.scalars(select(UsageRollupHourly))).one()
            assert rolled.hour == (created + timedelta(hours=2)).replace(
                minute=0, second=0, microsecond=0
            )
        async with app.state.database.sessions.begin() as db:
            await db.execute(
                delete(RequestAttempt).where(RequestAttempt.request_log_id == identity)
            )
            await db.execute(delete(RequestLog).where(RequestLog.id == identity))
        assert await job.backfill() == 1
        async with app.state.database.sessions() as db:
            assert await db.scalar(select(func.count()).select_from(UsageRollupHourly)) == 0
            assert await db.scalar(select(func.count()).select_from(RollupProcessedLog)) == 0
        assert await job.backfill() == 0

    run(client, check())


def test_rollup_rollback_and_locked_worker(client: TestClient, auth: dict[str, str]) -> None:
    request(client, auth)

    async def check() -> None:
        app = cast(FastAPI, client.app)
        job = RollupJob(app.state.database.sessions, app.state.gateway.models)
        async with app.state.database.sessions.begin() as db:
            await db.execute(text("SELECT pg_advisory_xact_lock(1100110011)"))
            assert await job.batch() is False
        with patch("app.services.rollups.statement", return_value="SELECT no_such_column"):
            with pytest.raises(ProgrammingError):
                await job.batch()
        async with app.state.database.sessions() as db:
            assert await db.scalar(select(func.count()).select_from(RollupProcessedLog)) == 0
        assert await job.backfill() == 1

    run(client, check())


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
