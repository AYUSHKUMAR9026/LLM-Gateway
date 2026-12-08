from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from sqlalchemy import select
from test_limits import client_of, limits

from app.core.auth import AuthContext
from app.db.models import Tenant
from app.repositories.budgets import BudgetRepository
from app.services.limits import Admission, LimitService

__all__ = ["limits"]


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
    import pytest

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
