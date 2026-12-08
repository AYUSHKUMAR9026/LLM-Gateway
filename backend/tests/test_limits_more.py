import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_api import BODY
from test_limits import admin, client_of, limits, phase5_client, tenant_id
from test_logging import logs
from test_tenants import app_of, create_key, create_tenant

from app.core.auth import AuthContext
from app.core.config import Settings
from app.db.models import Tenant
from app.repositories.budgets import BudgetRepository
from app.services.auth import Authenticator, KeySnapshot
from app.services.invalidation import AuthInvalidation
from app.services.limits import Admission, LimitService, period_bounds
from app.services.usage_logger import UsageLogger

# Imported fixtures remain visible to pytest.
__all__ = ["limits", "phase5_client"]


async def test_rebuild_lock_and_drift_event(limits: LimitService) -> None:
    async with limits.sessions() as session:
        tenant = (await session.scalars(select(Tenant))).one()
    context = AuthContext(tenant.id, tenant.slug, uuid4(), None, monthly_budget=Decimal("1"))
    item = Admission(context, "test", period_bounds(datetime.now(UTC))[0], 0, 0, [0] * 4)
    await asyncio.gather(*(limits.initialize(tenant.id, item.period) for _ in range(20)))
    assert limits.counters["rebuilds"] == 1
    result = await limits.budget(item, "reserve", 90_000_000, now=100)
    assert result is not None and result[3] == "warning"
    await limits.budget(item, "finish", 90_000_000, now=100)
    await asyncio.gather(*(limits.persist_events(tenant.id, item.period) for _ in range(5)))
    result_drift = await limits.reconcile(item)
    assert result_drift == {
        "redis_units": 90_000_000,
        "database_units": 0,
        "drift_units": 90_000_000,
    }
    async with limits.sessions() as session:
        events, total = await BudgetRepository(session).events(tenant.id)
    assert total == 2 and {event.kind for event in events} == {"warning", "reconciled_adjustment"}
    item.id = "live"
    await limits.budget(item, "reserve", 100, now=100)
    await client_of(limits).delete(limits.budget_keys(tenant.id, item.period)[0])
    await limits.initialize(tenant.id, item.period)
    assert (
        await client_of(limits).hget(limits.budget_keys(tenant.id, item.period)[0], "reserved")
        == "100"
    )


async def test_two_auth_caches_pubsub(limits: LimitService) -> None:
    writer = UsageLogger(limits.sessions, limits.settings)
    caches = [Authenticator(limits.sessions, limits.settings, writer) for _ in range(2)]
    listeners = [AuthInvalidation(limits.redis, cache) for cache in caches]
    context = AuthContext(uuid4(), "test", uuid4(), None)
    snapshot = KeySnapshot(context, "digest", "active", "active", None)
    for cache, listener in zip(caches, listeners, strict=True):
        cache.cache["prefix"] = (float("inf"), snapshot)
        listener.start()
    try:
        for _ in range(200):
            subscribers = await limits.redis.client.pubsub_numsub(listeners[0].channel)
            if subscribers[0][1] == 2:
                break
            await asyncio.sleep(0.005)
        else:
            pytest.fail("Both subscribers did not connect")
        await listeners[0].invalidate(tenant_id=context.tenant_id)
        for _ in range(200):
            if all(not cache.cache for cache in caches):
                break
            await asyncio.sleep(0.005)
        assert all(not cache.cache for cache in caches)
        await limits.redis.client.publish(listeners[0].channel, "bad-json")
        for _ in range(200):
            if limits.redis.counters["invalid_invalidation"] >= 2:
                break
            await asyncio.sleep(0.005)
        assert limits.redis.counters["invalid_invalidation"] == 2
    finally:
        await asyncio.gather(*(listener.close() for listener in listeners))


@pytest.mark.parametrize(
    "stream,failure",
    [(False, None), (True, None), (True, "stall_2_1000"), (False, "bad_request")],
)
def test_budget_actual_cost_and_stream_failure(
    phase5_client: TestClient,
    settings: Settings,
    auth: dict[str, str],
    stream: bool,
    failure: str | None,
) -> None:
    client = phase5_client
    state = app_of(client).state
    settings.stream_idle_timeout_seconds = 0.02
    state.gateway.executor.settings.stream_idle_timeout_seconds = 0.02
    state.gateway.models.models[0] = state.gateway.models.models[0].model_copy(
        update={
            "input_price_per_1m": Decimal("1"),
            "output_price_per_1m": Decimal("2"),
        }
    )
    identity = tenant_id(client, settings)
    path = f"/admin/tenants/{identity}/budget"
    client.put(path, json={"monthly_budget": "10"}, headers=admin(settings))
    response = client.post(
        "/v1/chat/completions",
        json={**BODY, "stream": stream},
        headers={**auth, **({"X-Mock-Failure": failure} if failure else {})},
    )
    assert response.status_code == (400 if failure == "bad_request" else 200)
    rows = logs(client)
    snapshot = client.get(path, headers=admin(settings)).json()
    assert Decimal(snapshot["spend"]) == rows[0].cost
    assert Decimal(snapshot["reserved"]) == 0
    assert rows[0].cost > 0 if failure != "bad_request" else rows[0].cost == 0
    if failure == "stall_2_1000":
        assert rows[0].usage_estimated and rows[0].completion_tokens > 0


def test_budget_header_off_and_not_configured(
    phase5_client: TestClient,
    settings: Settings,
    auth: dict[str, str],
) -> None:
    client = phase5_client
    identity = tenant_id(client, settings)
    path = f"/admin/tenants/{identity}/budget"
    assert client.get(path, headers=admin(settings)).json()["monthly_budget"] is None
    assert client.post(path + "/reconcile", headers=admin(settings)).status_code == 422
    assert (
        client.get(
            "/admin/budget-events", params={"kind": "bad"}, headers=admin(settings)
        ).status_code
        == 422
    )
    assert (
        client.get(f"/admin/tenants/{uuid4()}/budget", headers=admin(settings)).status_code == 404
    )
    client.put(path, json={"monthly_budget": "0"}, headers=admin(settings))
    snapshot = client.get(path, headers=admin(settings)).json()
    events = client.get(
        "/admin/budget-events",
        params={
            "kind": "warning",
            "period": snapshot["current_period"],
        },
        headers=admin(settings),
    ).json()
    assert events["total"] == 2
    settings.budget_header_enabled = False
    assert (
        "X-Gateway-Budget-State"
        not in client.post("/v1/chat/completions", json=BODY, headers=auth).headers
    )


def test_independent_keys_and_tenants(
    phase5_client: TestClient,
    settings: Settings,
    auth: dict[str, str],
) -> None:
    client = phase5_client
    identity = tenant_id(client, settings)
    key2 = create_key(client, identity)
    key1 = client.get(f"/admin/tenants/{identity}/keys", headers=admin(settings)).json()["data"]
    original = next(row for row in key1 if row["id"] != key2["id"])
    client.put(
        f"/admin/keys/{original['id']}/rate-limits", json={"rpm_limit": 1}, headers=admin(settings)
    )
    client.put(
        f"/admin/tenants/{identity}/rate-limits", json={"rpm_limit": 2}, headers=admin(settings)
    )
    assert client.post("/v1/chat/completions", json=BODY, headers=auth).status_code == 200
    assert client.post("/v1/chat/completions", json=BODY, headers=auth).status_code == 429
    other_auth = {"Authorization": "Bearer " + key2["key"]}
    assert client.post("/v1/chat/completions", json=BODY, headers=other_auth).status_code == 200
    assert client.post("/v1/chat/completions", json=BODY, headers=other_auth).status_code == 429
    tenant2 = create_tenant(client)
    key3 = create_key(client, tenant2["id"])
    assert (
        client.post(
            "/v1/chat/completions", json=BODY, headers={"Authorization": "Bearer " + key3["key"]}
        ).status_code
        == 200
    )


async def test_hard_budget_race_and_month_rollover(limits: LimitService) -> None:
    from test_limits import admission

    base = admission(limits, budget_enforcement="hard")
    keys = limits.budget_keys(base.context.tenant_id, base.period)
    await client_of(limits).hset(keys[0], mapping={"spend": "0", "reserved": "0"})

    async def reserve(index: int) -> list[str] | None:
        item = Admission(base.context, str(index), base.period, 0, 0, [0] * 4)
        return await limits.budget(item, "reserve", 1_000_000, now=100)

    results = await asyncio.gather(*(reserve(i) for i in range(200)))
    assert sum(result is not None and result[0] == "ok" for result in results) == 100
    assert await client_of(limits).hget(keys[0], "reserved") == "100000000"
    assert (await client_of(limits).hkeys(keys[4])).count("hard_block_started:") == 1
    base.period = datetime(2027, 1, 1, tzinfo=UTC)
    result = await limits.budget(base, "reserve", 10, now=100)
    assert result == ["ok", "0", "10", "ok"]
    assert await client_of(limits).hget(keys[0], "reserved") == "100000000"


def test_estimate_uses_highest_chain_prices_and_context_cap(limits: LimitService) -> None:
    from test_limits import admission

    from app.schemas.chat import ChatRequest

    primary = next(model for model in limits.models.models if model.name == "mock-primary")
    primary = primary.model_copy(
        update={
            "context_window": 16,
            "input_price_per_1m": Decimal("2"),
            "output_price_per_1m": Decimal("3"),
        }
    )
    fallback = limits.models.models[0].model_copy(
        update={"input_price_per_1m": Decimal("9"), "output_price_per_1m": Decimal("11")}
    )
    limits.models.models = [primary, fallback]
    context = admission(limits).context
    assert limits.estimate(ChatRequest(**BODY), context, primary.name) == (16, 16000)
    assert limits.estimate(ChatRequest(**{**BODY, "max_tokens": 100}), context, primary.name) == (
        16,
        16000,
    )
    permitted = AuthContext(context.tenant_id, "test", context.api_key_id, (primary.name,))
    assert limits.estimate(ChatRequest(**BODY), permitted, primary.name) == (16, 4000)


async def test_admission_period_matches_request_log_ingress_time(limits: LimitService) -> None:
    from test_limits import admission

    from app.schemas.chat import ChatRequest

    context = admission(limits).context
    # Admission may follow ingress across midnight; DB rebuilds group logs by ingress time.
    created_at = datetime(2026, 11, 30, 23, 59, 59, tzinfo=UTC)
    item = await limits.admit(
        context, ChatRequest(**BODY), "mock-echo", uuid4(), created_at=created_at
    )
    assert item.period == datetime(2026, 11, 1, tzinfo=UTC)
    await limits.finish(item, 0, Decimal(0))
