import argparse
import asyncio
import json
from unittest.mock import patch

import pytest
from sqlalchemy import select

from app.cli import execute, main
from app.core.config import Settings
from app.core.errors import GatewayError
from app.db.models import AdminUser, APIKey, RequestLog, Tenant, UsageRollupHourly
from app.db.session import Database


def test_create_admin_only_prompts_and_persists_hash(settings: Settings) -> None:
    password = "interactive-password-for-test"
    args = argparse.Namespace(command="create-admin", username="console-admin")
    with (
        patch("app.cli.Settings", return_value=settings),
        patch("app.cli.getpass", side_effect=[password, password]) as prompt,
    ):
        asyncio.run(execute(args))
    assert prompt.call_count == 2

    async def stored() -> None:
        database = Database(settings)
        try:
            async with database.sessions() as db:
                user = (await db.scalars(select(AdminUser))).one()
                assert user.username == "console-admin"
                assert user.password_hash.startswith("$argon2id$")
                assert password not in user.password_hash
        finally:
            await database.close()

    asyncio.run(stored())


def test_create_admin_rejects_mismatch_and_cli_password(settings: Settings) -> None:
    args = argparse.Namespace(command="create-admin", username="console-admin")
    with (
        patch("app.cli.Settings", return_value=settings),
        patch("app.cli.getpass", side_effect=["first-password", "second-password"]),
        pytest.raises(GatewayError, match="do not match"),
    ):
        asyncio.run(execute(args))
    with (
        patch(
            "sys.argv", ["cli", "create-admin", "--username", "admin", "--password", "forbidden"]
        ),
        pytest.raises(SystemExit) as exc,
    ):
        main()
    assert exc.value.code == 2


def test_rollup_cli_empty_database(settings: Settings, capsys: pytest.CaptureFixture[str]) -> None:
    with patch("app.cli.Settings", return_value=settings):
        asyncio.run(execute(argparse.Namespace(command="rollup", since=None)))
    assert "Completed 0 rollup batches." in capsys.readouterr().out


def test_demo_data_is_flagged_baseline_priced_and_idempotent(
    settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    args = argparse.Namespace(command="demo-data", slug="synthetic-sample")
    with patch("app.cli.Settings", return_value=settings):
        asyncio.run(execute(args))
        first = json.loads(capsys.readouterr().out)
        asyncio.run(execute(args))
        second = json.loads(capsys.readouterr().out)
        with pytest.raises(GatewayError, match="belongs to a non-demo tenant"):
            asyncio.run(execute(argparse.Namespace(command="demo-data", slug="test")))
    assert first["seeded_requests"] == 64
    assert second == {**first, "seeded_requests": 0}

    async def check() -> None:
        database = Database(settings)
        try:
            async with database.sessions() as db:
                tenant = (await db.scalars(select(Tenant).where(Tenant.slug == args.slug))).one()
                assert tenant.is_demo
                keys = await db.scalars(select(APIKey).where(APIKey.tenant_id == tenant.id))
                assert keys.one().status == "revoked"
                logs = list(await db.scalars(select(RequestLog)))
                assert len(logs) == 64
                assert all(
                    log.baseline_snapshotted and log.baseline_cost is not None for log in logs
                )
                assert all(log.request_body is None and log.response_body is None for log in logs)
                rollups = list(await db.scalars(select(UsageRollupHourly)))
                assert sum(row.baseline_snapshot_requests for row in rollups) == 64
        finally:
            await database.close()

    asyncio.run(check())
