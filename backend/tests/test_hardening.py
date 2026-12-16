import argparse
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_api import BODY
from test_logging import logs
from test_tenants import admin_headers, app_of, create_key, create_tenant

from app.cli import execute
from app.core.config import Settings
from app.core.errors import GatewayError

PRODUCTION: dict[str, Any] = {
    "_env_file": None,
    "app_env": "production",
    "admin_token": "synthetic-1234567890-admin-checkpoint",
    "key_hash_secret": "synthetic-1234567890-hash-checkpoint",
    "database_url": "postgresql+asyncpg://gateway:example-for-tests@localhost/gateway",
}


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"admin_token": "short"}, "strong secrets"),
        ({"key_hash_secret": "a" * 40}, "distinct, randomly generated"),
        ({"key_hash_secret": PRODUCTION["admin_token"]}, "distinct, randomly generated"),
        (
            {"database_url": "postgresql+asyncpg://gateway:gateway-dev-password@localhost/db"},
            "database credentials",
        ),
        ({"log_request_bodies": True}, "request-body logging"),
    ],
)
def test_production_rejects_insecure_configuration(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Settings(**(PRODUCTION | overrides))


@pytest.mark.parametrize("command", ["seed", "demo-data"])
async def test_production_disables_demo_commands(command: str) -> None:
    config = Settings(**PRODUCTION)
    with (
        patch("app.cli.Settings", return_value=config),
        pytest.raises(GatewayError, match="Demo fixtures"),
    ):
        await execute(argparse.Namespace(command=command))


def test_gateway_uuid_is_unique_with_shared_client_correlation(
    client: TestClient, auth: dict[str, str]
) -> None:
    chosen = str(uuid4())
    gateway_ids = set()
    for candidate in (chosen, chosen, "invalid id", ""):
        response = client.post(
            "/v1/chat/completions", json=BODY, headers={**auth, "X-Request-ID": candidate}
        )
        assert response.status_code == 200
        gateway_ids.add(UUID(response.headers["X-Gateway-Request-ID"]))
        if candidate == chosen:
            assert response.headers["X-Request-ID"] == chosen
        else:
            assert UUID(response.headers["X-Request-ID"])
    assert len(gateway_ids) == 4
    assert {row.id for row in logs(client)} == gateway_ids


def test_ambiguous_client_correlation_is_replaced(client: TestClient, auth: dict[str, str]) -> None:
    response = client.post(
        "/v1/chat/completions",
        json=BODY,
        headers=[*auth.items(), ("X-Request-ID", "first"), ("X-Request-ID", "second")],
    )
    assert response.status_code == 200
    assert UUID(response.headers["X-Request-ID"])


def test_non_json_completion_media_type_is_rejected(
    client: TestClient, auth: dict[str, str]
) -> None:
    response = client.post(
        "/v1/chat/completions",
        content=b"{}",
        headers={**auth, "Content-Type": "application/octet-stream"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"


def test_poisoned_batch_isolation(client: TestClient, auth: dict[str, str]) -> None:
    state = app_of(client).state
    assert client.portal is not None
    client.post("/v1/chat/completions", json=BODY, headers=auth)
    assert len(logs(client)) == 1

    async def submit() -> None:
        writer = state.usage_logger
        # Use a real record, with a new identity, beside the malformed row.
        async with state.database.sessions() as session:
            from app.db.models import RequestLog

            row = await session.get(RequestLog, logs_id)
            assert row is not None
            record = {c.name: getattr(row, c.name) for c in RequestLog.__table__.columns}
        record["id"] = uuid4()
        writer.submit({"id": uuid4(), "invalid_column": "bad"})
        writer.submit(record)
        await writer.flush()

    logs_id = logs(client)[0].id
    client.portal.call(submit)
    assert len(logs(client)) == 2
    assert state.usage_logger.failed_records == 1


@pytest.mark.parametrize("change", ["revoke", "suspend", "permissions"])
def test_immediate_cache_invalidation(client: TestClient, change: str) -> None:
    tenant = create_tenant(client)
    key = create_key(client, tenant["id"])
    headers = {"Authorization": "Bearer " + key["key"]}
    app_of(client).state.settings.auth_cache_ttl = 3600
    assert client.post("/v1/chat/completions", json=BODY, headers=headers).status_code == 200
    if change == "revoke":
        client.post(f"/admin/keys/{key['id']}/revoke", headers=admin_headers(client))
    else:
        update: dict[str, Any] = (
            {"status": "suspended"} if change == "suspend" else {"allowed_models": []}
        )
        client.patch(
            f"/admin/tenants/{tenant['id']}",
            headers=admin_headers(client),
            json=update,
        )
    assert client.post("/v1/chat/completions", json=BODY, headers=headers).status_code == (
        401 if change == "revoke" else 403
    )
