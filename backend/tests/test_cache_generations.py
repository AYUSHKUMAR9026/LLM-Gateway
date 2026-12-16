import asyncio
import json
import time
from collections.abc import AsyncIterator
from dataclasses import FrozenInstanceError
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
from redis.exceptions import ConnectionError
from sqlalchemy import func, select

from app.core.auth import AuthContext
from app.core.config import Settings
from app.db.models import CacheInvalidation, Tenant
from app.db.session import Database
from app.registry.models import ModelRegistry
from app.repositories.cache import CacheRepository
from app.schemas.chat import ChatRequest, NormalizedResponse
from app.services.cache import CacheService
from app.services.cache_generations import CacheGenerations, GenerationVector
from app.services.cache_policy import digest, keys, parse_tags
from app.services.redis_metrics import RedisMetrics


@pytest.fixture
async def generations(settings: Settings) -> AsyncIterator[CacheGenerations]:
    settings.cache_generation_refresh_seconds = 0.3
    database = Database(settings)
    service = CacheGenerations(database.sessions, settings)
    await service.start()
    yield service
    await service.close()
    await database.close()


async def tenant_of(service: CacheGenerations) -> UUID:
    async with service.sessions() as session:
        tenant = await session.scalar(select(Tenant.id))
        assert tenant is not None
        return tenant


async def bump(service: CacheGenerations, tenant: UUID | None, scope: str, value: str = "") -> None:
    await service.bump(
        tenant,
        scope,
        value,
        actor_type="admin",
        actor_id="admin",
        reason="test",
        request_id=uuid4().hex,
    )


async def test_scoped_atomic_bumps_and_startup(generations: CacheGenerations) -> None:
    tenant = await tenant_of(generations)
    old = generations.capture(tenant, "model", ("docs",))
    assert old == GenerationVector(tags=(("docs", 0),))
    with pytest.raises(FrozenInstanceError):
        old.tenant = 1  # type: ignore[misc]
    await asyncio.gather(*(bump(generations, tenant, "tenant") for _ in range(30)))
    await bump(generations, tenant, "model", "model")
    await bump(generations, tenant, "tag", "docs")
    await bump(generations, None, "global")
    captured = generations.capture(tenant, "model", ("docs",))
    assert captured == GenerationVector(1, 30, 1, (("docs", 1),))
    assert generations.capture(uuid4(), "model", ("docs",)) == GenerationVector(
        1, tags=(("docs", 0),)
    )
    assert generations.capture(tenant, "other", ("other",)) == GenerationVector(
        1, 30, tags=(("other", 0),)
    )
    assert old == GenerationVector(tags=(("docs", 0),))
    async with generations.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(CacheInvalidation)) == 33
    restarted = CacheGenerations(generations.sessions, generations.settings)
    try:
        await restarted.start()
        assert restarted.ready and restarted.capture(tenant, "model", ("docs",)) == captured
        restarted.apply((tenant, "tenant", ""), 29)
        assert restarted.capture(tenant, "model").tenant == 30
    finally:
        await restarted.close()


@pytest.mark.parametrize("pubsub", [True, False])
async def test_cross_instance_propagation(generations: CacheGenerations, pubsub: bool) -> None:
    tenant = await tenant_of(generations)
    second = CacheGenerations(
        generations.sessions,
        generations.settings.model_copy(update={"cache_generation_pubsub": pubsub}),
    )
    try:
        await second.start()
        # Wait for subscription before testing notification delivery alone.
        if pubsub:
            for _ in range(100):
                if second.counters["refreshes"] >= 2:
                    break
                await asyncio.sleep(0.01)
            assert second.counters["refreshes"] >= 2
            second.tasks[0].cancel()
            await asyncio.gather(second.tasks[0], return_exceptions=True)
        await bump(generations, tenant, "tenant")
        began = time.monotonic()
        for _ in range(100):
            if second.capture(tenant, "alias").tenant == 1:
                break
            await asyncio.sleep(0.01)
        assert second.capture(tenant, "alias").tenant == 1
        assert time.monotonic() - began < 0.3
    finally:
        await second.close()


async def test_generation_failures_and_notifications(generations: CacheGenerations) -> None:
    tenant = await tenant_of(generations)
    for scope, target, owner in (
        ("bad", "", tenant),
        ("global", "", tenant),
        ("model", "", tenant),
        ("tenant", "bad", tenant),
    ):
        with pytest.raises(ValueError):
            await bump(generations, owner, scope, target)
    for raw in (
        b"invalid",
        b"[]",
        b"{}",
        b'{"tenant":null,"scope":"tag","value":"t","generation":1}',
        b'{"tenant":123,"scope":"tenant","value":"","generation":1}',
    ):
        generations.notification(raw)
    assert generations.counters["invalid_notifications"] == 5
    with patch.object(generations.redis, "publish", new=AsyncMock(side_effect=ConnectionError)):
        await bump(generations, tenant, "tenant")
    assert generations.capture(tenant, "alias").tenant == 1
    assert generations.counters["publish_errors"] == 1
    generations.notification(
        json.dumps(
            {"tenant": str(tenant), "scope": "tenant", "value": "", "generation": 0}
        ).encode()
    )
    assert generations.capture(tenant, "alias").tenant == 1
    # The failure injection below measures one explicit refresh. Background propagation
    # is exercised separately and can otherwise call the same mock concurrently.
    await generations.close()
    prior_errors = generations.counters["refresh_errors"]
    generations.refreshed_at = float("-inf")
    with patch.object(generations, "refresh", new=AsyncMock(side_effect=RuntimeError)):
        await generations.safe_refresh()
    assert not generations.ready and generations.counters["refresh_errors"] == prior_errors + 1
    await generations.refresh()
    assert generations.ready


@pytest.mark.parametrize(
    "header,expected,valid",
    [
        ("", (), True),
        ("Docs, pricing-v2,docs", ("docs", "pricing-v2"), True),
        ("a,b,c,d,e", ("a", "b", "c", "d", "e"), True),
        ("x" * 64, ("x" * 64,), True),
        ("x" * 65, (), False),
        ("a,b,c,d,e,f", (), False),
        ("a,", (), False),
        ("x y", (), False),
        ("é", (), False),
        ("a/b", (), False),
        (" ", (), False),
    ],
)
def test_tag_parsing(header: str, expected: tuple[str, ...], valid: bool) -> None:
    assert parse_tags(header) == (expected, valid)


def test_key_versions_and_legacy_fingerprint() -> None:
    tenant = uuid4()
    request = ChatRequest.model_validate(
        {
            "model": "alias",
            "messages": [{"role": "user", "content": "text"}],
            "temperature": 0,
        }
    )
    original = keys(request, tenant, "")
    assert original[0].startswith("v3:")
    assert original[1] == digest(
        {
            "version": "v1",
            "tenant": str(tenant),
            "scope": "",
            "model": "alias",
            "messages": [],
            "parameters": {
                p: getattr(request, p)
                for p in (
                    "temperature",
                    "top_p",
                    "max_tokens",
                    "stop",
                    "seed",
                    "response_format",
                    "presence_penalty",
                    "frequency_penalty",
                )
            },
        }
    )
    for vector, tags, version in (
        (GenerationVector(1), (), "1"),
        (GenerationVector(tenant=1), (), "1"),
        (GenerationVector(model=1), (), "1"),
        (GenerationVector(tags=(("docs", 1),)), ("docs",), "1"),
        (GenerationVector(), ("docs",), "1"),
        (GenerationVector(), (), "2"),
    ):
        changed = keys(request, tenant, "", vector, tags, version)
        assert changed[0] != original[0] and changed[1] != original[1]


@pytest.mark.parametrize("scope", ["global", "tenant", "model", "tag"])
@pytest.mark.parametrize("mode", ["exact", "semantic"])
async def test_cache_scopes_and_inflight_race(settings: Settings, scope: str, mode: str) -> None:
    settings.cache_command_timeout = 0.5
    settings.cache_lookup_timeout_ms = 1000
    settings.cache_semantic_vector_timeout_ms = 1000
    database = Database(settings)
    cache = CacheService(database.sessions, settings, RedisMetrics())
    await cache.start()
    try:
        tenant = await tenant_of(cache.generations)
        context = AuthContext(tenant, "test", uuid4(), None, cache_mode=mode)
        request = ChatRequest.model_validate(
            {
                "model": "mock-echo",
                "messages": [{"role": "user", "content": "hello world"}],
                "temperature": 0,
            }
        )
        model = next(
            m for m in ModelRegistry.load(settings.models_path).models if m.name == request.model
        )
        response = NormalizedResponse.model_validate(
            {
                "id": "original",
                "model": "echo",
                "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4},
            }
        )
        old = cache.eligible(request, context, True, "", tags_header="docs")
        cache.delivered(old, response, uuid4(), model, True, None)
        await cache.flush()
        check = cache.eligible(request, context, True, "", tags_header="docs")
        if mode == "semantic":
            await cache.redis.command("DEL", cache.redis_key(old.key))
        assert (await cache.lookup(check)).hit
        owner = None if scope == "global" else tenant
        target = request.model if scope == "model" else "docs" if scope == "tag" else ""
        await bump(cache.generations, owner, scope, target)
        new = cache.eligible(request, context, True, "", tags_header="docs")
        assert new.key != old.key
        assert not (await cache.lookup(new)).hit
        # The old request completes AFTER invalidation and must retain its original vector.
        cache.delivered(old, response, uuid4(), model, True, None)
        await cache.flush()
        assert not (
            await cache.lookup(cache.eligible(request, context, True, "", tags_header="docs"))
        ).hit
        if mode == "semantic":
            async with database.sessions.begin() as session:
                assert await CacheRepository(session).cleanup(1, 100000) == 1
        cache.delivered(new, response, uuid4(), model, True, None)
        await cache.flush()
        with patch.object(cache.redis, "command", wraps=cache.redis.command) as commands:
            assert (
                await cache.lookup(cache.eligible(request, context, True, "", tags_header="docs"))
            ).hit
            assert commands.await_count == 1
            assert commands.call_args.args[0] == "GET"
        # Model versions and tag sets isolate both cache paths.
        assert not (
            await cache.lookup(
                cache.eligible(request, context, True, "", tags_header="docs", cache_version="2")
            )
        ).hit
        assert not (
            await cache.lookup(cache.eligible(request, context, True, "", tags_header="other"))
        ).hit
        invalid = cache.eligible(request, context, True, "", tags_header="invalid tag")
        assert invalid.headers()["X-Gateway-Cache-Warning"] == "invalid_cache_tags"
        cache.generations.refreshed_at = float("-inf")
        unavailable = cache.eligible(request, context, True, "")
        assert not unavailable.policy.lookup and not unavailable.policy.store
        assert unavailable.reason == "generation_unavailable"
        stale = cache.capture_generation(request, context, request.model, "")
        await cache.generations.refresh()
        refreshed = cache.eligible(request, context, True, "", generation_snapshot=stale)
        assert cache.generations.ready and refreshed.reason == "generation_unavailable"
        assert not refreshed.policy.lookup and not refreshed.policy.store
    finally:
        await cache.close()
        await database.close()


async def test_parallel_lookups_and_repeated_bumps(settings: Settings) -> None:
    from dataclasses import replace

    database = Database(settings)
    cache = CacheService(database.sessions, settings, RedisMetrics())
    await cache.start()
    try:
        tenant = await tenant_of(cache.generations)
        context = AuthContext(tenant, "test", uuid4(), None, cache_mode="exact")
        response = NormalizedResponse.model_validate(
            {
                "id": "race",
                "model": "echo",
                "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4},
            }
        )
        request = ChatRequest.model_validate(
            {
                "model": "mock-echo",
                "temperature": 0.1,
                "messages": [{"role": "user", "content": "hello world"}],
            }
        )
        model = next(
            m for m in ModelRegistry.load(settings.models_path).models if m.name == "mock-echo"
        )

        async def traffic() -> None:
            for _ in range(15):
                result = cache.eligible(request, context, True, "")
                captured = result.generations
                await cache.lookup(result)
                if result.hit:
                    assert result.entry is not None
                    assert result.entry.generation_tenant == captured.tenant
                    assert cache.matches(result.entry, result, exact=True)
                else:
                    cache.delivered(result, response, uuid4(), model, True, None)
                assert result.generations == captured

        async def invalidate() -> None:
            for _ in range(30):
                await bump(cache.generations, tenant, "tenant")

        await asyncio.gather(*(traffic() for _ in range(10)), invalidate())
        await cache.flush()
        async with database.sessions() as session:
            assert await session.scalar(select(func.count()).select_from(CacheInvalidation)) == 30
        assert cache.generations.capture(tenant, "mock-echo").tenant == 30
        # Stale cleanup must not wait behind a row another transaction is using.
        semantic = cache.eligible(request, replace(context, cache_mode="semantic"), True, "")
        cache.delivered(semantic, response, uuid4(), model, True, None)
        await cache.flush()
        await bump(cache.generations, tenant, "tenant")
        from app.db.models import CacheEntry

        async with database.sessions.begin() as locker:
            assert await locker.scalar(select(CacheEntry).with_for_update()) is not None
            async with asyncio.timeout(2):
                async with database.sessions.begin() as session:
                    assert await CacheRepository(session).cleanup(1, 100000) == 0
        async with database.sessions.begin() as session:
            assert await CacheRepository(session).cleanup(1, 100000) == 1
    finally:
        await cache.close()
        await database.close()


async def test_app_lifecycle_loads_generations_and_stops_refresh(settings: Settings) -> None:
    from app.db.models import CacheGeneration
    from app.main import create_app

    database = Database(settings)
    try:
        async with database.sessions.begin() as session:
            tenant = await session.scalar(select(Tenant.id))
            assert tenant is not None
            session.add(CacheGeneration(tenant_id=tenant, scope_type="tenant", generation=7))
        app = create_app(settings)
        async with app.router.lifespan_context(app):
            cache: CacheService = app.state.cache
            assert cache.generations.ready
            assert cache.generations.capture(tenant, "mock-echo").tenant == 7
            assert cache.generations.tasks
        assert not cache.generations.tasks
        assert cache.writer is not None and cache.writer.done()
    finally:
        await database.close()
