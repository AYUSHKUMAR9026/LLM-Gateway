"""Durable monotonic generations with synchronous, immutable request snapshots."""

import asyncio
import json
import logging
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, cast
from uuid import UUID, uuid4

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import Table, func, select
from sqlalchemy.dialects.postgresql import insert

from app.core.config import Settings
from app.db.models import CacheGeneration, CacheInvalidation
from app.db.session import SessionFactory
from app.observability.context import inc

ScopeKey = tuple[UUID | None, str, str]


@dataclass(frozen=True)
class GenerationVector:
    global_: int = 0
    tenant: int = 0
    model: int = 0
    tags: tuple[tuple[str, int], ...] = ()

    def canonical(self) -> dict[str, Any]:
        return {
            "global": self.global_,
            "tenant": self.tenant,
            "model": self.model,
            "tags": dict(self.tags),
        }


ZERO_GENERATIONS = GenerationVector()
GenerationSnapshot = tuple[GenerationVector, bool]


class CacheGenerations:
    def __init__(self, sessions: SessionFactory, settings: Settings) -> None:
        self.sessions, self.settings = sessions, settings
        self.values: dict[ScopeKey, int] = {}
        self.refreshed_at = float("-inf")
        self.counters: Counter[str] = Counter()
        self.tasks: list[asyncio.Task[None]] = []
        # A dedicated connection avoids sharing request-path pools or deadlines.
        self.redis: Redis = Redis.from_url(
            settings.cache_redis_url.get_secret_value(),
            socket_connect_timeout=1,
            socket_timeout=2,
        )
        self.channel = settings.cache_redis_prefix + ":generations:" + settings.db_schema

    @property
    def ready(self) -> bool:
        # Fail open to the provider if refresh cannot uphold the consistency bound.
        return (
            time.monotonic() - self.refreshed_at <= self.settings.cache_generation_refresh_seconds
        )

    def capture(self, tenant: UUID, model: str, tags: tuple[str, ...] = ()) -> GenerationVector:
        values = self.values
        return GenerationVector(
            values.get((None, "global", ""), 0),
            values.get((tenant, "tenant", ""), 0),
            values.get((tenant, "model", model), 0),
            tuple((tag, values.get((tenant, "tag", tag), 0)) for tag in tags),
        )

    def apply(self, key: ScopeKey, generation: int) -> None:
        # Notifications, refresh results and concurrent local bumps can arrive out of order.
        self.values[key] = max(self.values.get(key, 0), generation)

    async def refresh(self) -> None:
        began = time.monotonic()
        async with self.sessions() as session:
            rows = (await session.scalars(select(CacheGeneration))).all()
        for row in rows:
            self.apply((row.tenant_id, row.scope_type, row.scope_value), row.generation)
        # Measure validity from query START: an overlapping bump may not be visible.
        self.refreshed_at = began
        self.counters["refreshes"] += 1
        inc("generation_refreshes", "all")

    async def start(self) -> None:
        await self.safe_refresh()
        self.tasks.append(asyncio.create_task(self.refresh_loop(), name="cache-generation-refresh"))
        if self.settings.cache_generation_pubsub:
            self.tasks.append(asyncio.create_task(self.listen(), name="cache-generation-pubsub"))

    async def safe_refresh(self) -> None:
        try:
            async with asyncio.timeout(self.settings.cache_generation_refresh_seconds):
                await self.refresh()
        except Exception:
            self.counters["refresh_errors"] += 1
            logging.getLogger("gateway").warning("cache_generation_refresh_failed")

    async def refresh_loop(self) -> None:
        while True:
            # Refresh before validity expires, allowing time for the query to finish.
            await asyncio.sleep(self.settings.cache_generation_refresh_seconds / 2)
            await self.safe_refresh()

    async def bump(
        self,
        tenant: UUID | None,
        scope: str,
        value: str,
        *,
        actor_type: str,
        actor_id: str,
        reason: str,
        request_id: str,
    ) -> CacheInvalidation:
        if scope not in ("global", "tenant", "model", "tag"):
            raise ValueError("Unknown generation scope")
        if (scope == "global") != (tenant is None):
            raise ValueError("Only global scope has no tenant")
        if (scope in ("model", "tag")) != bool(value):
            raise ValueError("Only model and tag scopes require a target")
        statement = insert(cast(Table, CacheGeneration.__table__)).values(
            id=uuid4(),
            tenant_id=tenant,
            scope_type=scope,
            scope_value=value,
            generation=1,
        )
        query = statement.on_conflict_do_update(
            constraint="uq_cache_generation",
            set_={"generation": CacheGeneration.generation + 1, "updated_at": func.now()},
        ).returning(CacheGeneration.generation)
        async with self.sessions.begin() as session:
            generation = int((await session.execute(query)).scalar_one())
            audit = CacheInvalidation(
                actor_type=actor_type,
                actor_id=actor_id,
                tenant_id=tenant,
                scope=scope,
                target=value,
                generation_before=generation - 1,
                generation_after=generation,
                entries_removed=None,
                reason=reason,
                request_id=request_id,
            )
            session.add(audit)
            await session.flush()
        # No await between commit and local application. Never publish uncommitted state.
        self.apply((tenant, scope, value), generation)
        try:
            await self.redis.publish(
                self.channel,
                json.dumps(
                    {
                        "tenant": str(tenant) if tenant else None,
                        "scope": scope,
                        "value": value,
                        "generation": generation,
                    }
                ),
            )
        except (RedisError, OSError):
            self.counters["publish_errors"] += 1
        return audit

    def notification(self, raw: bytes) -> None:
        try:
            data = json.loads(raw)
            if data["tenant"] is not None and not isinstance(data["tenant"], str):
                raise ValueError("Invalid tenant identifier")
            tenant = UUID(data["tenant"]) if data["tenant"] else None
            scope, value, generation = data["scope"], data["value"], data["generation"]
            if (
                scope not in ("global", "tenant", "model", "tag")
                or (scope == "global") != (tenant is None)
                or not isinstance(value, str)
                or type(generation) is not int
                or generation < 0
            ):
                raise ValueError("Invalid notification")
            self.apply((tenant, scope, value), generation)
        except (ValueError, TypeError, KeyError):
            self.counters["invalid_notifications"] += 1

    async def listen(self) -> None:
        while True:
            try:
                async with self.redis.pubsub() as subscription:
                    await subscription.subscribe(self.channel)
                    # Close the subscribe/startup window using a durable snapshot.
                    await self.safe_refresh()
                    while True:
                        message = await subscription.get_message(
                            ignore_subscribe_messages=True,
                            timeout=1,
                        )
                        if message is not None:
                            self.notification(message["data"])
            except (RedisError, OSError):
                self.counters["pubsub_errors"] += 1
                await asyncio.sleep(min(1, self.settings.cache_generation_refresh_seconds / 2))

    async def close(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.tasks.clear()
        await self.redis.aclose()
