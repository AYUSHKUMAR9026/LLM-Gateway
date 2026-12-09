import asyncio
import json
from decimal import Decimal

import pytest
from conftest import TEST_KEY
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.types import Message, Scope
from test_api import BODY
from test_limits import admin, phase5_client, tenant_id
from test_logging import logs
from test_tenants import app_of

from app.core.config import Settings
from app.db.models import CacheEntry, RequestLog, Tenant
from app.db.session import Database
from app.main import create_app

__all__ = ["phase5_client"]


@pytest.mark.parametrize("logging_enabled", [True, False])
async def test_disconnect_refunds_tokens_and_charges_partial_budget(
    settings: Settings,
    logging_enabled: bool,
) -> None:
    settings.redis_command_timeout = 1
    settings.redis_connect_timeout = 1
    settings.usage_logging_enabled = logging_enabled
    settings.default_tpm = 10_000
    database = Database(settings)
    async with database.sessions.begin() as session:
        tenant = (await session.scalars(select(Tenant))).one()
        tenant.monthly_budget = Decimal("1")
        tenant.cache_mode = "semantic"
        identity = tenant.id
    await database.close()
    app = create_app(settings)
    incoming: asyncio.Queue[Message] = asyncio.Queue()
    await incoming.put(
        {
            "type": "http.request",
            "body": json.dumps(
                {
                    **BODY,
                    "stream": True,
                    "max_tokens": 100,
                    "temperature": 0.1,
                }
            ).encode(),
            "more_body": False,
        }
    )
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "server": ("test", 80),
        "client": ("test", 1),
        "headers": [
            (b"authorization", ("Bearer " + TEST_KEY).encode()),
            (b"content-type", b"application/json"),
            (b"x-mock-failure", b"stall_2_1000"),
        ],
    }
    disconnected = False

    async def send(message: Message) -> None:
        nonlocal disconnected
        if message["type"] == "http.response.body" and b"Mock " in message["body"]:
            disconnected = True
            await incoming.put({"type": "http.disconnect"})

    async with app.router.lifespan_context(app):
        state = app.state
        state.gateway.models.models[0] = state.gateway.models.models[0].model_copy(
            update={
                "input_price_per_1m": Decimal("1"),
                "output_price_per_1m": Decimal("2"),
            }
        )
        await asyncio.wait_for(app(scope, incoming.get, send), 5)
        assert disconnected
        await state.usage_logger.flush()
        await state.cache.flush()
        keys = [
            key
            async for key in state.redis.client.scan_iter(
                f"{settings.redis_prefix}:{{{identity}}}:budget:*:counter"
            )
        ]
        counter = await state.redis.client.hgetall(keys[0])
        assert counter["reserved"] == "0" and int(counter["spend"]) > 0
        async with state.database.sessions() as session:
            assert list(await session.scalars(select(CacheEntry))) == []
            rows = list(await session.scalars(select(RequestLog)))
        if logging_enabled:
            assert len(rows) == 1 and rows[0].usage_estimated
            assert (
                rows[0].completion_tokens == 2
                and rows[0].cost == Decimal(counter["spend"]) / 100_000_000
            )
        else:
            assert rows == []


def test_retries_fallback_reserve_once(
    phase5_client: TestClient,
    settings: Settings,
    auth: dict[str, str],
) -> None:
    client = phase5_client
    identity = tenant_id(client, settings)
    app_of(client).state.settings.retry_base_delay_ms = 0
    client.put(
        f"/admin/tenants/{identity}/rate-limits", json={"rpm_limit": 1}, headers=admin(settings)
    )
    client.put(
        f"/admin/tenants/{identity}/budget", json={"monthly_budget": "1"}, headers=admin(settings)
    )
    response = client.post(
        "/v1/chat/completions", json={**BODY, "model": "mock-primary"}, headers=auth
    )
    assert response.status_code == 200 and int(response.headers["X-Gateway-Attempts"]) > 1
    assert response.headers["X-RateLimit-Remaining-Requests"] == "0"
    assert len(logs(client)) == 1
    snapshot = client.get(f"/admin/tenants/{identity}/budget", headers=admin(settings)).json()
    assert snapshot["reserved"] == "0"
