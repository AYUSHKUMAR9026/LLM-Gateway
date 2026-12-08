from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_api import BODY
from test_limits import admin, client_of, limits, phase5_client, tenant_id
from test_logging import logs
from test_tenants import app_of

from app.core.auth import AuthContext
from app.core.config import Settings
from app.db.models import Tenant
from app.repositories.budgets import BudgetRepository
from app.services.limits import Admission, LimitService, period_bounds

__all__ = ["limits", "phase5_client"]


async def test_outbox_race_removal_and_previous_month(limits: LimitService) -> None:
    async with limits.sessions() as session:
        tenant = (await session.scalars(select(Tenant))).one()
    context = AuthContext(tenant.id, tenant.slug, uuid4(), None, monthly_budget=Decimal("1"))
    period = datetime(2026, 11, 1, tzinfo=UTC)
    item = Admission(context, "first", period, 0, 0, [0] * 4)
    await limits.budget(item, "reserve", 90_000_000, now=100)
    keys = limits.budget_keys(tenant.id, period)
    original = BudgetRepository.event
    raced = False

    async def crossing(repo: BudgetRepository, **values: Any) -> bool:
        nonlocal raced
        if not raced:
            raced = True
            item.id = "second"
            await limits.budget(item, "reserve", 15_000_000, now=100)
        return await original(repo, **values)

    with patch.object(BudgetRepository, "event", new=crossing):
        await limits.persist_events(tenant.id, period)
    assert await limits.redis.client.get(keys[5]) is None
    # Policy removal and rollover must not hide an old outbox or expired reservations.
    async with limits.sessions.begin() as session:
        current = await session.get(Tenant, tenant.id)
        assert current is not None
        current.monthly_budget = None
    await limits.redis.client.set(
        limits.settings.redis_prefix + ":{invalid}:budget:invalid:events", "bad"
    )
    await limits.sweep()
    assert await limits.redis.client.get(keys[5]) == "1"
    assert await client_of(limits).hget(keys[0], "reserved") == "0"
    assert limits.counters["invalid_outbox_key"] == 1
    async with limits.sessions() as session:
        events, total = await BudgetRepository(session).events(tenant.id, period=period)
    assert total == 3 and [event.kind for event in events].count("warning") == 2
    await limits.persist_events(tenant.id, period)
    async with limits.sessions() as session:
        _, total = await BudgetRepository(session).events(tenant.id, period=period)
    assert total == 3


async def test_outbox_failed_commit_replays(limits: LimitService) -> None:
    async with limits.sessions() as session:
        tenant = (await session.scalars(select(Tenant))).one()
    context = AuthContext(tenant.id, tenant.slug, uuid4(), None, monthly_budget=Decimal("1"))
    item = Admission(context, "first", datetime(2026, 12, 1, tzinfo=UTC), 0, 0, [0] * 4)
    await limits.budget(item, "reserve", 90_000_000, now=100)
    with patch.object(
        BudgetRepository, "event", new=AsyncMock(side_effect=RuntimeError("DB failure"))
    ):
        with pytest.raises(RuntimeError):
            await limits.persist_events(tenant.id, item.period)
    keys = limits.budget_keys(tenant.id, item.period)
    assert await limits.redis.client.get(keys[5]) is None
    await limits.persist_events(tenant.id, item.period)
    assert await limits.redis.client.get(keys[5]) == "1"
    with patch.object(limits.redis, "call", new=AsyncMock(return_value=None)):
        await limits.sweep()


async def test_reaper_zero_or_missing_reservations_and_counter(limits: LimitService) -> None:
    from test_limits import admission

    item = admission(limits)
    keys = limits.budget_keys(item.context.tenant_id, item.period)
    assert await limits.redis.script("reap", keys[:3], [100]) == 0
    await client_of(limits).hset(keys[0], mapping={"spend": "0", "reserved": "0"})
    await client_of(limits).hset(keys[1], mapping={"zero": "0"})
    await limits.redis.client.zadd(keys[2], {"zero": 100, "missing": 100})
    assert await limits.redis.script("reap", keys[:3], [100]) == 2
    assert await client_of(limits).hget(keys[0], "reserved") == "0"
    assert await limits.redis.client.zcard(keys[2]) == 0


def test_counter_loss_rebuilds_paid_logs_and_negative_drift_is_recorded(
    phase5_client: TestClient,
    settings: Settings,
    auth: dict[str, str],
) -> None:
    import asyncio

    client = phase5_client
    state = app_of(client).state
    identity = tenant_id(client, settings)
    path = f"/admin/tenants/{identity}/budget"
    state.gateway.models.models[0] = state.gateway.models.models[0].model_copy(
        update={
            "input_price_per_1m": Decimal("1"),
            "output_price_per_1m": Decimal("2"),
        }
    )
    assert (
        client.put(path, json={"monthly_budget": "1"}, headers=admin(settings)).status_code == 200
    )
    assert (
        client.post(
            "/v1/chat/completions", json={**BODY, "max_tokens": 1}, headers=auth
        ).status_code
        == 200
    )
    (record,) = logs(client)
    assert record.cost == Decimal("0.000003")
    period = period_bounds(record.created_at)[0]
    keys = state.limits.budget_keys(record.tenant_id, period)
    original_rebuilds = state.limits.counters["rebuilds"]

    async def lose_and_rebuild() -> None:
        await state.redis.client.delete(*keys)
        await asyncio.gather(
            *(state.limits.initialize(record.tenant_id, period) for _ in range(20))
        )

    assert client.portal is not None
    client.portal.call(lose_and_rebuild)
    assert state.limits.counters["rebuilds"] == original_rebuilds + 1
    assert Decimal(client.get(path, headers=admin(settings)).json()["spend"]) == record.cost

    async def undercount() -> None:
        await state.redis.client.hset(keys[0], "spend", "0")

    client.portal.call(undercount)
    drift = client.post(path + "/reconcile", headers=admin(settings)).json()
    assert drift["drift_units"] == -300
    assert Decimal(client.get(path, headers=admin(settings)).json()["spend"]) == record.cost
    events = client.get(
        "/admin/budget-events",
        params={
            "tenant_id": identity,
            "kind": "reconciled_adjustment",
        },
        headers=admin(settings),
    ).json()
    assert events["total"] == 1


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("admission_delay,provider_delay,attempts", [(0.6, 0, 0), (0.2, 0.3, 1)])
def test_admission_shares_ingress_deadline(
    phase5_client: TestClient,
    settings: Settings,
    auth: dict[str, str],
    stream: bool,
    admission_delay: float,
    provider_delay: float,
    attempts: int,
) -> None:
    import asyncio

    client = phase5_client
    state = app_of(client).state
    identity = tenant_id(client, settings)
    path = f"/admin/tenants/{identity}/budget"
    client.put(path, json={"monthly_budget": "1"}, headers=admin(settings))
    assert client.get("/v1/models", headers=auth).status_code == 200
    settings.request_deadline_seconds = 0.4
    state.gateway.providers["mock"].delay = provider_delay
    original = state.limits.admit

    async def delayed(*args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(admission_delay)
        return await original(*args, **kwargs)

    with patch.object(state.limits, "admit", new=delayed):
        response = client.post(
            "/v1/chat/completions", json={**BODY, "stream": stream}, headers=auth
        )
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "request_deadline_exceeded"
    (record,) = logs(client)
    assert record.attempts == attempts and record.cost == 0
    assert client.get(path, headers=admin(settings)).json()["reserved"] == "0"
