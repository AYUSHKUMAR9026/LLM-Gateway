import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_api import BODY
from test_tenants import admin_headers, app_of, create_key, create_tenant

from app.core.config import Settings
from app.db.models import RequestLog
from app.main import create_app
from app.repositories.usage import UsageRepository


def test_aggregation(client: TestClient) -> None:
    a, b = create_tenant(client, "a"), create_tenant(client, "b")
    key_a, key_b = create_key(client, a["id"]), create_key(client, b["id"])

    async def insert() -> None:
        records: list[dict[str, Any]] = []
        for i, (tenant, key, model, provider, day, status) in enumerate(
            [
                (a, key_a, "mock-echo", "mock", 1, "success"),
                (a, key_a, "mock-echo", "mock", 1, "error"),
                (b, key_b, "gpt-4o-mini", "openai", 2, "success"),
                (a, key_a, "gpt-4o-mini", "openai", 2, "success"),
            ]
        ):
            records.append(
                {
                    "id": uuid4(),
                    "tenant_id": UUID(tenant["id"]),
                    "api_key_id": UUID(key["id"]),
                    "requested_model": model,
                    "resolved_model": model,
                    "provider": provider,
                    "upstream_model": model,
                    "status": status,
                    "error_type": None,
                    "http_status": 200 if status == "success" else 503,
                    "prompt_tokens": 10 + 20 * i,
                    "completion_tokens": 20 + 20 * i,
                    "total_tokens": 30 + 40 * i,
                    "usage_estimated": False,
                    "input_price_per_million": Decimal(1),
                    "output_price_per_million": Decimal(2),
                    "cost": Decimal(i + 1) / 10,
                    "latency_ms": Decimal(10 + 20 * i),
                    "time_to_first_token_ms": None,
                    "stream": False,
                    "cache_status": None,
                    "created_at": datetime(2026, 1, day, tzinfo=UTC),
                    "request_body": None,
                    "response_body": None,
                }
            )
        async with app_of(client).state.database.sessions.begin() as session:
            await UsageRepository(session).insert(records)

    assert client.portal is not None
    client.portal.call(insert)
    headers = admin_headers(client)
    for grouping in ("day", "model", "provider", "tenant"):
        result = client.get("/admin/usage", headers=headers, params={"group_by": grouping}).json()
        assert result["total"] == 2
        rows = result["data"]
        assert sum(row["requests"] for row in rows) == 4
        assert sum(row["success_count"] for row in rows) == 3
        assert sum(row["error_count"] for row in rows) == 1
        assert sum(row["prompt_tokens"] for row in rows) == 160
        assert sum(row["completion_tokens"] for row in rows) == 200
        assert sum(row["total_tokens"] for row in rows) == 360
        assert sum(Decimal(row["total_cost"]) for row in rows) == Decimal(1)
        if grouping in ("model", "provider"):
            mock = next(row for row in rows if row["group"] in ("mock-echo", "mock"))
            assert Decimal(mock["avg_latency_ms"]) == 20
            assert Decimal(mock["p95_latency_ms"]) == 29
        page = client.get(
            "/admin/usage", headers=headers, params={"group_by": grouping, "limit": 1, "offset": 1}
        ).json()
        assert page["total"] == 2 and len(page["data"]) == 1
    filters = {
        "tenant_id": a["id"],
        "model": "mock-echo",
        "provider": "mock",
        "from": "2026-01-01T00:00:00Z",
        "to": "2026-01-02T00:00:00Z",
    }
    rows = client.get("/admin/usage", headers=headers, params=filters).json()["data"]
    assert len(rows) == 1 and rows[0]["requests"] == 2
    for params in (
        {"from": "2026-01-02T00:00:00Z", "to": "2026-01-01T00:00:00Z"},
        {"from": "2026-01-02T00:00:00"},
        {"group_by": "hour"},
    ):
        assert client.get("/admin/usage", headers=headers, params=params).status_code == 400


async def test_concurrency_and_shutdown_flush(settings: Settings, auth: dict[str, str]) -> None:
    settings.auth_cache_ttl = 10
    settings.usage_batch_size = 50
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/v1/models", headers=auth)).status_code == 200
            gate = asyncio.Semaphore(20)

            async def call() -> httpx.Response:
                async with gate:
                    return await client.post("/v1/chat/completions", json=BODY, headers=auth)

            responses = await asyncio.gather(*(call() for _ in range(200)))
            assert all(response.status_code == 200 for response in responses)
            ids = {UUID(response.headers["X-Gateway-Request-ID"]) for response in responses}
            assert len(ids) == 200
    # Lifespan closes the writer after draining; reconnect to inspect persisted records.
    from app.db.session import Database

    database = Database(settings)
    try:
        async with database.sessions() as session:
            rows = list(await session.scalars(select(RequestLog)))
        assert {row.id for row in rows} == ids
        assert all(row.status == "success" and row.total_tokens == 4 for row in rows)
        assert sum(row.prompt_tokens for row in rows) == 200
        assert sum(row.completion_tokens for row in rows) == 600
        assert app.state.usage_logger.dropped_records == app.state.usage_logger.failed_records == 0
    finally:
        await database.close()


def test_body_limit(client: TestClient, auth: dict[str, str]) -> None:
    app_of(client).state.settings.max_body_bytes = 100
    for content in ("x" * 101, iter([b"x" * 60, b"x" * 60])):
        response = client.post("/v1/chat/completions", content=content, headers=auth)
        assert response.status_code == 413
        assert response.json()["error"]["code"] == "request_too_large"
        assert response.headers["X-Request-ID"]
