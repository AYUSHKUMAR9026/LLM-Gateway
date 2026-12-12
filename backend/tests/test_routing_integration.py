import asyncio
import os
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_cache_http import enable, flush
from test_routing import chat, context, registry
from test_routing_http import set_routing, tenant_id
from test_tenants import admin_headers, app_of

from alembic import command
from app.core.config import Settings
from app.db.session import Database
from app.services.cache_policy import keys
from app.services.gateway import Gateway
from app.services.limits import LimitService
from app.services.redis_runtime import RedisRuntime


def test_migration_upgrade_downgrade_upgrade(settings: Settings) -> None:
    schema = "migration_" + uuid4().hex
    config = settings.model_copy(update={"db_schema": schema})

    async def execute(sql: str) -> list[tuple[object, ...]]:
        database = Database(config)
        try:
            async with database.engine.begin() as connection:
                result = await connection.execute(text(sql))
                return [tuple(row) for row in result] if result.returns_rows else []
        finally:
            await database.close()

    asyncio.run(execute(f'CREATE SCHEMA "{schema}"'))
    alembic = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    try:
        with patch.dict(
            os.environ,
            {"DB_SCHEMA": schema, "DATABASE_URL": settings.database_url.get_secret_value()},
        ):
            command.upgrade(alembic, "0008")
            asyncio.run(
                execute(f"INSERT INTO tenants(id,name,slug) VALUES ('{uuid4()}','Legacy','legacy')")
            )
            for _ in range(2):
                command.upgrade(alembic, "head")
                assert asyncio.run(
                    execute(
                        "SELECT routing_mode,routing_policy,routing_default_tier,"
                        "routing_engine FROM tenants"
                    )
                ) == [("off", "balanced", "powerful", "rules")]
                assert (
                    len(
                        asyncio.run(
                            execute(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema=current_schema() AND table_name='request_logs' "
                                "AND column_name IN ('routed_tier','routed_model','route_policy',"
                                "'route_engine','router_version','route_confidence','route_reasons',"
                                "'route_overridden_by','route_latency_us','route_mode','shadow_tier')"
                            )
                        )
                    )
                    == 11
                )
                command.downgrade(alembic, "0008")
                assert asyncio.run(execute("SELECT name FROM tenants")) == [("Legacy",)]
            command.upgrade(alembic, "head")
    finally:
        asyncio.run(execute(f'DROP SCHEMA "{schema}" CASCADE'))


def test_auto_keys_and_admission_prices(settings: Settings) -> None:
    models = registry()
    ctx = replace(context(), routing_mode="on")
    gateway = Gateway(models, {})
    request = chat("hi", max_tokens=100)
    model, _ = gateway.resolve(request, None, ctx)
    assert model.name == "small"
    service = LimitService(RedisRuntime(settings), Database(settings).sessions, settings, models)
    small = service.estimate(request, ctx, model.name)
    powerful = service.estimate(request, ctx, "powerful")
    assert small[1] == 0 and powerful[1] > 0
    identity = uuid4()
    assert keys(request, identity, "", cache_version="policy-1") == keys(
        request, identity, "", cache_version="policy-1"
    )
    assert keys(request, identity, "", cache_version="policy-1") != keys(
        request, identity, "", cache_version="policy-2"
    )
    assert keys(request, identity, "") != keys(
        request.model_copy(update={"model": "small"}), identity, ""
    )


def test_auto_cache_separates_tier_hints(client: TestClient, auth: dict[str, str]) -> None:
    state = app_of(client).state
    service = state.gateway
    # Add a mock powerful alias to the existing provider transport.
    original = service.models.models[0]
    larger = original.model_copy(
        update={
            "name": "mock-large",
            "tier": "powerful",
            "cache_version": "different",
            "input_price_per_1m": Decimal(2),
        }
    )
    service.models.models.append(larger)
    service.available.update(d.id for d in larger.routes())
    identity = tenant_id(client)
    client.patch(
        f"/admin/tenants/{identity}",
        headers=admin_headers(client),
        json={"allowed_models": ["mock-echo", "mock-large"]},
    )
    enable(client, "exact")
    set_routing(client, mode="on")
    state.cache.settings.cache_lookup_timeout_ms = 2000
    state.cache.settings.cache_command_timeout = 1
    payload = {
        "model": "auto",
        "messages": [{"role": "user", "content": "A stable greeting"}],
        "temperature": 0,
        "max_tokens": 100,
    }
    first = client.post(
        "/v1/chat/completions", headers={**auth, "X-Gateway-Route-Tier": "small"}, json=payload
    )
    assert first.status_code == 200, first.text
    flush(client)
    second = client.post(
        "/v1/chat/completions", headers={**auth, "X-Gateway-Route-Tier": "powerful"}, json=payload
    )
    assert second.status_code == 200, second.text
    assert second.headers["X-Gateway-Route-Model"] == "mock-large"
    assert second.headers["X-Gateway-Cache"] != "hit-exact"
    flush(client)
    repeated = client.post(
        "/v1/chat/completions", headers={**auth, "X-Gateway-Route-Tier": "powerful"}, json=payload
    )
    assert repeated.headers["X-Gateway-Cache"] == "hit-exact"
    invalidated = client.post(
        "/admin/cache/invalidate",
        headers={**admin_headers(client), "X-Gateway-Route-Tier": "powerful"},
        json={
            "tenant_id": identity,
            "scope": "request",
            "request": payload,
            "reason": "routing namespace test",
        },
    )
    assert invalidated.status_code == 200, invalidated.text
    third = client.post(
        "/v1/chat/completions", headers={**auth, "X-Gateway-Route-Tier": "powerful"}, json=payload
    )
    assert third.status_code == 200 and third.headers["X-Gateway-Cache"] != "hit-exact"


def test_collection_dogfoods_gateway_mock(
    client: TestClient, auth: dict[str, str], tmp_path: Path
) -> None:
    import httpx

    from app.eval.collect_routing_data import Collector, read_jsonl
    from app.eval.routing_dataset import Prompt

    records = [
        Prompt.model_validate(
            {
                "id": str(i),
                "group_id": "mock",
                "category": "mock",
                "difficulty": 1,
                "messages": [{"role": "user", "content": "Hello"}],
                "verifier": {"type": "exact", "expected": "Mock response: Hello"},
            }
        )
        for i in range(2)
    ]
    out = tmp_path / "results.jsonl"

    async def run() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_of(client)), base_url="http://gateway"
        ) as http:
            collector = Collector(
                http,
                app_of(client).state.gateway.models,
                {"small": "mock-echo"},
                out,
                key=auth["Authorization"].split()[1],
                max_calls=2,
                daily_cap=2,
                rpm=60000,
                tpm=6000000,
                concurrency=2,
            )
            result = await collector.run(records)
            assert result["calls"] == 2 and len(collector.pending(records)) == 0

    assert client.portal
    client.portal.call(run)
    rows = read_jsonl(out)
    assert len(rows) == 2 and all(row["verification"]["passed"] for row in rows)
