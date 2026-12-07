import argparse
import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError
from test_tenants import admin_headers, app_of, create_key, create_tenant

from app.cli import execute, main
from app.core.keys import generate_key, hash_key
from app.repositories.keys import KeyRepository


def test_cache_eviction_and_expiry(client: TestClient) -> None:
    state = app_of(client).state
    state.settings.auth_cache_ttl = 60
    state.settings.auth_cache_max_entries = 1
    tenant = create_tenant(client)
    key = create_key(client, tenant["id"])
    headers = {"Authorization": "Bearer " + key["key"]}
    assert client.get("/v1/models", headers=headers).status_code == 200
    assert client.get("/v1/models", headers=headers).status_code == 200
    other = create_key(client, tenant["id"])
    assert (
        client.get("/v1/models", headers={"Authorization": "Bearer " + other["key"]}).status_code
        == 200
    )
    assert len(state.authenticator.cache) == 1
    prefix, raw = generate_key()

    async def insert_expiring() -> None:
        async with state.database.sessions.begin() as session:
            await KeyRepository(session).create(
                UUID(tenant["id"]),
                "expires",
                prefix,
                hash_key(raw, state.settings.key_hash_secret.get_secret_value()),
                datetime.now(UTC) + timedelta(seconds=0.5),
            )

    assert client.portal is not None
    client.portal.call(insert_expiring)
    assert client.get("/v1/models", headers={"Authorization": "Bearer " + raw}).status_code == 200
    client.portal.call(asyncio.sleep, 0.6)
    assert client.get("/v1/models", headers={"Authorization": "Bearer " + raw}).status_code == 401


def test_auth_db_failure_and_readiness(client: TestClient) -> None:
    state = app_of(client).state
    key = create_key(client, create_tenant(client)["id"])
    with patch.object(state.authenticator, "lookup", new=AsyncMock(side_effect=SQLAlchemyError())):
        response = client.get("/v1/models", headers={"Authorization": "Bearer " + key["key"]})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "auth_unavailable"
    with patch.object(state.database, "ready", new=AsyncMock(return_value=False)):
        response = client.get("/readyz")
    assert response.status_code == 503 and response.json()["database"] == {"connected": False}
    assert response.json()["error"]["code"] == "database_unavailable"


def test_cli_commands(client: TestClient, capsys: pytest.CaptureFixture[str]) -> None:
    state = app_of(client).state
    assert client.portal is not None
    with patch("app.cli.Settings", return_value=state.settings):
        client.portal.call(
            execute, argparse.Namespace(command="create-tenant", name="CLI", slug="cli")
        )
        tenant = json.loads(capsys.readouterr().out)
        client.portal.call(
            execute, argparse.Namespace(command="create-key", name="CLI", tenant_id=tenant["id"])
        )
        key = json.loads(capsys.readouterr().out)
        assert (
            client.get("/v1/models", headers={"Authorization": "Bearer " + key["key"]}).status_code
            == 200
        )
        with patch("sys.argv", ["app.cli", "create-tenant", "--name", "CLI", "--slug", "cli"]):
            with pytest.raises(SystemExit) as error:
                main()
        assert error.value.code == 1
    assert "conflict" in capsys.readouterr().err
    assert client.get("/admin/usage", headers=admin_headers(client)).json()["data"] == []


def test_cli_invalid_arguments_are_safe(
    client: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    with (
        patch("app.cli.Settings", return_value=app_of(client).state.settings),
        patch("sys.argv", ["app.cli", "create-key", "--tenant-id", "invalid"]),
        pytest.raises(SystemExit) as error,
    ):
        main()
    assert error.value.code == 1
    assert "Traceback" not in capsys.readouterr().err
