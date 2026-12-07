from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from test_api import BODY
from test_logging import logs
from test_tenants import admin_headers, app_of, create_key, create_tenant


def test_gateway_uuid_and_collision(client: TestClient, auth: dict[str, str]) -> None:
    chosen = str(uuid4())
    for candidate in (chosen, chosen, "invalid", ""):
        response = client.post(
            "/v1/chat/completions", json=BODY, headers={**auth, "X-Gateway-Request-ID": candidate}
        )
        assert response.status_code == 200
        assert UUID(response.headers["X-Gateway-Request-ID"])
        if candidate == chosen:
            assert response.headers["X-Gateway-Request-ID"] == chosen
    assert len(logs(client)) == 3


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
