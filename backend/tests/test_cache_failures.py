import asyncio
import time
import zlib
from dataclasses import replace
from decimal import Decimal
from typing import Any, cast
from unittest.mock import AsyncMock, PropertyMock, patch
from uuid import uuid4

import pytest
from redis.exceptions import ConnectionError
from sqlalchemy import select
from starlette.requests import Request
from starlette.types import Message
from test_cache_http import BODY

from app.api.chat import until_disconnect
from app.core.auth import AuthContext
from app.core.config import Settings
from app.core.errors import GatewayError
from app.db.models import CacheEntry, Tenant
from app.db.session import Database
from app.registry.models import ModelRegistry
from app.schemas.chat import ChatRequest, NormalizedResponse
from app.services.cache import CacheRecord, CacheService, decode, encode
from app.services.embeddings import EmbeddingLRU, SentenceTransformerEmbedder
from app.services.redis_metrics import RedisMetrics


@pytest.fixture
async def cache(settings: Settings) -> Any:
    db = Database(settings)
    service = CacheService(db.sessions, settings, RedisMetrics())
    await service.start()
    async with db.sessions() as session:
        tenant = await session.scalar(select(Tenant))
        assert tenant is not None
        cast(Any, service).test_context = AuthContext(
            tenant.id, "test", uuid4(), None, cache_mode="semantic"
        )
    yield service
    await service.close()
    await db.close()


def state(cache: Any, **kw: Any) -> Any:
    return cache.eligible(ChatRequest(**BODY), replace(cache.test_context, **kw), True, "")


def record(cache: Any) -> CacheRecord:
    item = state(cache)
    return CacheRecord(
        id=uuid4(),
        tenant_id=item.context.tenant_id,
        scope_key="",
        model_alias="mock-echo",
        context_fingerprint=item.fingerprint,
        request_hash=item.key,
        source_text="hello world",
        embedding_model="fake-hash-v1",
        response=NormalizedResponse.model_validate(
            {
                "id": "original",
                "model": "echo",
                "choices": [{"message": {"content": "answer"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 2, "total_tokens": 4},
            }
        ),
        original_cost=Decimal("0.01"),
        original_provider="mock",
        original_model="echo",
        created=time.time(),
        expires=time.time() + 60,
        source_request_id=uuid4(),
        mode="semantic",
    )


@pytest.mark.parametrize(
    "error,counter,reason",
    [
        (TimeoutError(), "lookup_timeouts", "lookup_timeout"),
        (RuntimeError(), "lookup_errors", "lookup_error"),
        (asyncio.QueueFull(), "embedder_queue_full", "embedder_busy"),
    ],
)
async def test_lookup_failures(cache: Any, error: Exception, counter: str, reason: str) -> None:
    with (
        patch.object(cache.redis, "command", new=AsyncMock(return_value=None)),
        patch.object(cache.embedder, "embed", new=AsyncMock(side_effect=error)),
    ):
        result = await cache.lookup(state(cache))
    assert not result.hit and result.reason == reason and cache.counters[counter] == 1


async def test_lookup_deadline_and_threshold(cache: Any) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    cache.settings.cache_similarity_threshold = 0.95

    async def slow_embed(text: str) -> list[float]:
        await asyncio.sleep(1)
        return [1.0] * 384

    cache.settings.cache_lookup_timeout_ms = 5
    with (
        patch.object(cache.redis, "command", new=AsyncMock(return_value=None)),
        patch.object(cache.raw_embedder, "embed", side_effect=slow_embed),
    ):
        assert (await cache.lookup(state(cache))).reason == "lookup_timeout"
    cache.settings.cache_lookup_timeout_ms = 150
    entry = record(cache)
    row = SimpleNamespace(
        **{
            **entry.model_dump(),
            "request_hash": "different-exact-key",
            "response": entry.response.model_dump(mode="json"),
            "created_at": datetime.fromtimestamp(entry.created, UTC),
            "expires_at": datetime.fromtimestamp(entry.expires, UTC),
        }
    )
    for similarity, hit in ((0.949, False), (0.95, True), (0.951, True)):
        with (
            patch.object(cache.redis, "command", new=AsyncMock(return_value=None)),
            patch(
                "app.services.cache.CacheRepository.nearest",
                new=AsyncMock(return_value=(row, similarity)),
            ),
        ):
            assert (await cache.lookup(state(cache))).hit == hit
    with (
        patch.object(cache.redis, "command", new=AsyncMock(return_value=None)),
        patch(
            "app.services.cache.CacheRepository.nearest", new=AsyncMock(return_value=(row, 0.95))
        ),
        patch("sqlalchemy.orm.SessionTransaction.commit", side_effect=RuntimeError),
    ):
        result = await cache.lookup(state(cache))
        assert not result.hit and result.reason == "lookup_error"


async def test_uncanonicalizable_input_is_skipped(cache: Any) -> None:
    request = ChatRequest(**BODY, response_format={"unsupported": float("nan")})
    result = cache.eligible(request, cache.test_context, True, "")
    assert result.reason == "uncanonicalizable_request"
    assert not result.policy.lookup and not result.policy.store


async def test_corrupt_and_guard(cache: Any) -> None:
    with pytest.raises(ValueError):
        decode(zlib.compress(b"x" * 10000), 1)
    with patch.object(cache.redis, "command", new=AsyncMock(return_value=b"invalid")):
        assert (await cache.lookup(state(cache))).reason == "lookup_error"
    original = record(cache)
    for change in (
        {"tenant_id": uuid4()},
        {"scope_key": "other"},
        {"model_alias": "other"},
        {"context_fingerprint": "other"},
        {"expires": 0},
        {"request_hash": "other"},
    ):
        assert not cache.matches(original.model_copy(update=change), state(cache), exact=True)
    with (
        patch.object(cache.redis, "command", new=AsyncMock(return_value=encode(original))),
        patch.object(cache.guard, "allows", new=AsyncMock(return_value=False)),
        patch.object(cache.embedder, "embed", new=AsyncMock(side_effect=RuntimeError)),
    ):
        assert not (await cache.lookup(state(cache))).hit


async def test_redis_guard_recovery(cache: Any) -> None:
    with patch.object(
        cache.redis.batcher, "execute_command", new=AsyncMock(side_effect=ConnectionError)
    ) as command:
        for _ in range(cache.settings.cache_error_threshold + 1):
            assert await cache.redis.command("GET", "x") is None
        assert command.await_count == cache.settings.cache_error_threshold
        assert cache.redis.counters["guard_skipped"] == 1
    cache.redis.blocked_until = 0
    with patch.object(cache.redis.batcher, "execute_command", new=AsyncMock(return_value=b"ok")):
        assert await cache.redis.command("GET", "x") == b"ok"
        assert cache.redis.errors == 0
    await cache.redis.batcher.close()
    assert await cache.redis.command("GET", "x") is None
    assert cache.redis.counters["errors"] == cache.settings.cache_error_threshold + 1


async def test_admin_inventory_reports_partial_redis_scan(cache: Any) -> None:
    with patch.object(
        cache.redis,
        "command",
        new=AsyncMock(side_effect=[(1, [b"expired", b"corrupt"]), None, b"invalid", None]),
    ):
        stats = await cache.statistics(None, None, None, None)
    assert stats["exact_only_storage"] == {
        "entry_count": 0,
        "total_size_bytes": 0,
        "inventory_complete": False,
    }


async def test_store_errors_and_queue(cache: Any) -> None:
    result, entry = state(cache), record(cache)
    with (
        patch.object(cache.embedder, "embed", new=AsyncMock(side_effect=RuntimeError)),
        patch.object(cache.redis, "command", new=AsyncMock(return_value=None)),
    ):
        await cache._persist([("store", result, entry)])
    assert cache.counters["store_embedding_errors"] == cache.counters["writer_redis_errors"] == 1
    result.embedding_attempted, result.embedding = True, [1.0] * 384
    with patch(
        "app.services.cache.CacheRepository.upsert", new=AsyncMock(side_effect=RuntimeError)
    ):
        await cache._persist([("store", result, entry)])
    assert cache.counters["writer_db_errors"] == 1
    with patch.object(cache.queue, "put_nowait", side_effect=asyncio.QueueFull):
        cache.enqueue("store", result, entry)
    assert cache.counters["queue_drops"] == 1
    producer = ModelRegistry.load(cache.settings.models_path).models[0]
    with patch.object(cache, "enqueue") as enqueue:
        cache.delivered(result, entry.response, uuid4(), producer, False, None)
        cache.delivered(result, entry.response, uuid4(), producer, True, RuntimeError())
        assert result.reason == "response_error"
        cache.delivered(result, None, uuid4(), producer, True, None)
        assert result.reason == "response_incomplete"
        assert not enqueue.called
        cache.delivered(
            result,
            entry.response,
            uuid4(),
            producer.model_copy(update={"cache": False}),
            True,
            None,
        )
        assert result.reason == "producer_cache_disabled"
    with patch.object(cache, "_persist", new=AsyncMock(side_effect=RuntimeError)):
        cache.enqueue("store", result, entry)
        await cache.flush()
    assert cache.counters["writer_errors"] == 1


async def test_background_cleanup_and_startup_failure(settings: Settings) -> None:
    db = Database(settings)
    config = settings.model_copy(
        update={"cache_embedder": "sentence-transformers", "cache_cleanup_interval": 0.001}
    )
    service = CacheService(db.sessions, config, RedisMetrics())
    with (
        patch.object(SentenceTransformerEmbedder, "start", new=AsyncMock(side_effect=RuntimeError)),
        patch("sqlalchemy.ext.asyncio.AsyncSession.scalar", new=AsyncMock(side_effect=OSError)),
        patch(
            "app.services.cache.CacheRepository.cleanup", new=AsyncMock(side_effect=RuntimeError)
        ),
    ):
        with patch.object(
            service.redis.batcher, "prewarm", new=AsyncMock(side_effect=ConnectionError)
        ):
            await service.start()
        for _ in range(100):
            if service.counters["cleanup_errors"]:
                break
            await asyncio.sleep(0.05)
        assert service.counters["embedder_startup_errors"] == 1
        assert service.counters["lookup_startup_errors"] == 1
        assert service.redis.counters["startup_errors"] == 1
        assert service.counters["cleanup_errors"] > 0
        with patch.object(service, "flush", new=AsyncMock(side_effect=TimeoutError)):
            await service.close()
    await db.close()


async def test_lookup_pool_warm_failure_can_recover(cache: Any) -> None:
    with patch("sqlalchemy.ext.asyncio.AsyncEngine.connect", side_effect=OSError):
        await cache.warm_lookup_pool()
    assert cache.counters["lookup_pool_warm_errors"] == 1
    await cache.warm_lookup_pool()
    assert cache._warmed


async def test_vector_subdeadline_does_not_wait_for_database_cleanup(cache: Any) -> None:
    cancelled = asyncio.Event()
    release = asyncio.Event()

    async def slow_query(*args: Any) -> None:
        try:
            await asyncio.sleep(1)
        finally:
            cancelled.set()
            await release.wait()

    cache.settings.cache_semantic_vector_timeout_ms = 10
    cache.settings.cache_db_pool_size = 1
    with (
        patch.object(cache.redis, "command", new=AsyncMock(return_value=None)),
        patch.object(cache, "_read_semantic", side_effect=slow_query),
    ):
        try:
            result = await asyncio.wait_for(cache.lookup(state(cache)), 0.5)
            assert result.reason == "lookup_timeout" and result.embedding is not None
            await asyncio.wait_for(cancelled.wait(), 0.5)
            assert len(cache.vector_tasks) == 1
            assert cache.counters["semantic_timed_out"] == 1
            assert cache.performance()["stages"]["vector"]["samples"] == 1
            # The cancelling query still owns the only vector slot.
            result = await cache.lookup(state(cache))
            assert result.reason == "lookup_timeout"
            assert cache.counters["semantic_timed_out"] == 2
            assert len(cache.performance(raw=True)["stages"]["vector"]["values_ms"]) == 1
        finally:
            release.set()


@pytest.mark.parametrize(
    "stage", ["redis", "redis_hit", "exact_guard", "admission", "inference", "lru", "vector"]
)
async def test_result_delivered_after_deadline_is_discarded(cache: Any, stage: str) -> None:
    loop = asyncio.get_running_loop()
    clock = loop.time
    shield = asyncio.shield
    offset = 0.0

    async def redis(*args: Any) -> bytes | None:
        nonlocal offset
        if stage in {"redis", "redis_hit"}:
            offset = 1.0
        return exact_blob if stage in {"redis_hit", "exact_guard"} else None

    async def allows(*args: Any) -> bool:
        nonlocal offset
        if stage == "exact_guard":
            offset = 1.0
        return True

    acquire = cache.semantic_guard.acquire

    def admit() -> int | None:
        nonlocal offset
        ticket: int | None = acquire()
        if stage == "admission":
            offset = 1.0
        return ticket

    async def embed(text: str, **kwargs: Any) -> list[float]:
        nonlocal offset
        offset = 1.0
        return [1.0] + [0.0] * 383

    async def finish_vector(task: asyncio.Task[Any]) -> Any:
        nonlocal offset
        value = await shield(task)
        offset = 1.0
        return value

    accepted = (record(cache), 0.99, False)
    exact_blob = encode(accepted[0])
    with (
        patch.object(loop, "time", side_effect=lambda: clock() + offset),
        patch.object(cache.redis, "command", side_effect=redis),
        patch.object(cache.guard, "allows", side_effect=allows),
        patch.object(cache.semantic_guard, "acquire", side_effect=admit),
        patch.object(cache, "_read_semantic", new=AsyncMock(return_value=accepted)) as query,
    ):
        if stage == "vector":
            with patch("app.services.cache.asyncio.shield", side_effect=finish_vector):
                result = await cache.lookup(state(cache))
            query.assert_awaited_once()
            assert result.embedding is not None
        else:
            target = cache.embedder if stage == "lru" else cache.raw_embedder
            with patch.object(target, "embed", side_effect=embed) as embedding:
                result = await cache.lookup(state(cache))
            if stage in {"redis", "redis_hit", "exact_guard", "admission"}:
                embedding.assert_not_awaited()
            else:
                embedding.assert_awaited_once()
            assert result.embedding is None and not cache.embedder.values
            query.assert_not_awaited()
        assert result.reason == "lookup_timeout" and not result.hit
        assert sum(cache.performance()["lookup_histogram"]["counts"]) == 1


async def test_store_only_policy_skips_cache_lookup(cache: Any) -> None:
    result = cache.eligible(ChatRequest(**BODY), cache.test_context, True, "no-cache")
    with patch.object(cache.redis, "command", new=AsyncMock()) as redis:
        assert await cache.lookup(result) is result
    redis.assert_not_awaited()


async def test_disconnect_cancels_queued_semantic_lookup(cache: Any) -> None:
    worker = SentenceTransformerEmbedder(cache.settings)
    worker.scheduler.batch_window = 1
    cache.settings.cache_semantic_max_wait_ms = 2000
    cache.settings.cache_lookup_timeout_ms = 3000
    cache.raw_embedder = worker
    cache.embedder = EmbeddingLRU(worker, 4)
    queued = asyncio.Event()
    incoming: asyncio.Queue[Message] = asyncio.Queue()
    request = Request({"type": "http"}, receive=incoming.get)
    schedule = worker.scheduler._schedule

    def notify() -> None:
        schedule()
        if worker.scheduler.queued:
            queued.set()

    with (
        patch.object(worker.scheduler, "_schedule", side_effect=notify),
        patch.object(worker.scheduler, "encode") as encode,
        patch.object(cache.redis, "command", new=AsyncMock(return_value=None)),
    ):
        operation = asyncio.create_task(until_disconnect(request, cache.lookup(state(cache))))
        try:
            await asyncio.wait_for(queued.wait(), 1)
            await incoming.put({"type": "http.disconnect"})
            with pytest.raises(GatewayError, match="Client disconnected"):
                await operation
            assert worker.pending == 0
            assert worker.scheduler.counters["abandoned_cancelled"] == 1
            encode.assert_not_called()
        finally:
            operation.cancel()
            await asyncio.gather(operation, return_exceptions=True)


async def test_shutdown_drains_inflight_cache_write(cache: Any) -> None:
    entered = asyncio.Event()
    release = asyncio.Event()
    persist = cache._persist

    async def paused_write(batch: list[Any]) -> None:
        entered.set()
        await release.wait()
        await persist(batch)

    entry = record(cache)
    with patch.object(cache, "_persist", side_effect=paused_write):
        cache.enqueue("store", state(cache), entry)
        await asyncio.wait_for(entered.wait(), 5)
        shutdown = asyncio.create_task(cache.close())
        try:
            await asyncio.sleep(0)
            assert not shutdown.done()
        finally:
            release.set()
            await asyncio.wait_for(shutdown, 5)
    async with cache.sessions() as session:
        saved = await session.get(CacheEntry, entry.id)
        assert saved is not None and saved.source_request_id == entry.source_request_id


async def test_writer_coalesces_duplicate_keys_and_drops_expired_rows(cache: Any) -> None:
    item = state(cache)
    first = record(cache).model_copy(update={"mode": "exact"})
    latest = first.model_copy(update={"id": uuid4()})
    expired = first.model_copy(update={"request_hash": "expired", "expires": time.time() - 1})
    with patch.object(cache.redis, "command", new=AsyncMock(return_value=True)) as command:
        await cache._persist([("store", item, row) for row in (first, latest, expired)])
    command.assert_awaited_once()
    awaited = command.await_args
    assert awaited is not None
    args = awaited.args
    assert args[:2] == ("SETEX", cache.redis_key(first.request_hash))
    assert decode(args[3], cache.settings.cache_max_entry_bytes).id == latest.id


async def test_real_scheduler_selection_with_fake_inference(cache: Any) -> None:
    worker = SentenceTransformerEmbedder(cache.settings)
    worker.scheduler.encode = lambda texts: [[1.0] + [0.0] * 383 for _ in texts]
    cache.raw_embedder = worker
    cache.embedder = EmbeddingLRU(worker, 4)
    cache.settings.cache_semantic_max_wait_ms = 100

    def fresh(content: str) -> Any:
        request = ChatRequest(**{**BODY, "messages": [{"role": "user", "content": content}]})
        return cache.eligible(request, cache.test_context, True, "")

    with (
        patch.object(cache.redis, "command", new=AsyncMock(return_value=None)),
        patch.object(cache, "_read_semantic", new=AsyncMock(return_value=None)),
    ):
        completed = await cache.lookup(fresh("lookup"))
        assert completed.embedding is not None
        background = fresh("store")
        await cache._store_embedding(background)
        assert background.embedding is not None
        stats = cache.performance()
        assert stats["completed"] == 1 and stats["embedding"]["texts"] == 2

        with patch.object(type(worker), "pending", new_callable=PropertyMock, return_value=1):
            queued = fresh("store while busy")
            await cache._store_embedding(queued)
            assert queued.embedding is None

        expired = fresh("previously timed out")
        expired.reason = "lookup_timeout"
        await cache._store_embedding(expired)
        assert expired.embedding is None

        worker.scheduler.service_ms = 200
        worker.scheduler.last_probe = worker.scheduler.clock()
        busy = await cache.lookup(fresh("lookup while slow"))
        assert busy.reason == "embedder_busy"
        await cache._store_embedding(busy)
        assert busy.embedding is None


async def test_byok_exact_storage_failure_is_observable(cache: Any) -> None:
    result, entry = state(cache, credential_mode="byok", cache_mode="exact"), record(cache)
    with patch.object(cache.redis, "command", new=AsyncMock(return_value=None)):
        cache.enqueue("store", result, entry)
        assert result.write_done is not None
        assert await result.write_done is False
    assert cache.counters["writer_redis_errors"] == 1


async def test_byok_semantic_guard_and_promotion(cache: Any) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    context = replace(cache.test_context, credential_mode="byok", cache_mode="semantic")

    def probe(prompt: str) -> Any:
        request = ChatRequest(**{**BODY, "messages": [{"role": "user", "content": prompt}]})
        return cache.eligible(request, context, True, "")

    seed = probe("What is a mutex?")
    entry = record(cache).model_copy(
        update={
            "request_hash": seed.key,
            "source_text": "What is a mutex?",
            "context_fingerprint": seed.fingerprint,
        }
    )
    row = SimpleNamespace(
        **{
            **entry.model_dump(),
            "response": entry.response.model_dump(mode="json"),
            "created_at": datetime.fromtimestamp(entry.created, UTC),
            "expires_at": datetime.fromtimestamp(entry.expires, UTC),
        }
    )
    with patch.object(cache.redis, "command", new=AsyncMock(return_value=None)):
        with patch("app.services.cache.CacheRepository.ranked", new=AsyncMock(return_value=[])):
            assert (await cache.lookup(seed)).reason == "no_semantic_candidate"
        with patch(
            "app.services.cache.CacheRepository.ranked", new=AsyncMock(return_value=[(row, 0.99)])
        ):
            hit = await cache.lookup(probe("What does a mutex mean?"))
            assert hit.status == "hit_semantic"
            rejected = await cache.lookup(probe("What is the purpose of a mutex?"))
            assert rejected.reason == "guard_rejected:guard_definition_scope"
    seed.entry = entry.model_copy(update={"mode": "exact"})
    seed.status = "hit_exact"
    with patch.object(cache, "enqueue") as enqueue:
        cache.delivered(seed, entry.response, uuid4(), None, True, None)
        enqueue.assert_called_once()
        assert enqueue.call_args.args[2].mode == "semantic"


async def test_byok_write_diagnostics(cache: Any) -> None:
    from app.services.accounting import RequestAccounting

    result, entry = state(cache, credential_mode="byok", cache_mode="exact"), record(cache)
    accounting = RequestAccounting(cast(Any, None), result.context, uuid4(), result.request)
    accounting.cache = result
    with patch.object(cache.queue, "put_nowait", side_effect=asyncio.QueueFull):
        cache.enqueue("store", result, entry)
        await accounting.observe_cache_write()
        assert result.write_status == "queue_full"
    with patch.object(cache, "_persist", new=AsyncMock(side_effect=RuntimeError)):
        cache.enqueue("store", result, entry)
        await accounting.observe_cache_write()
        assert result.write_status == "exact_failed"
    result.write_done = asyncio.get_running_loop().create_future()
    with patch("app.services.accounting.asyncio.wait_for", new=AsyncMock(side_effect=TimeoutError)):
        await accounting.observe_cache_write()
    assert result.write_status == "pending"
    result.write_done.cancel()


async def test_compatible_auto_fallback_cache_is_rekeyed(cache: Any) -> None:
    from app.routing.features import ADAPTIVE_VERSION, CONFIG
    from app.routing.router import RouteDecision
    from app.services.accounting import RequestAccounting

    context = replace(
        cache.test_context,
        credential_mode="byok",
        cache_mode="exact",
        provider_config_version=":byok:test",
    )
    request = ChatRequest(**{**BODY, "model": "auto", "reasoning_effort": "auto"})
    accounting = RequestAccounting(cast(Any, None), context, uuid4(), request)
    accounting.cache_service = cache
    accounting.route = RouteDecision(
        requested_model="auto",
        routed_tier="small",
        routed_model="initial",
        policy="balanced",
        engine="rules",
        router_version=ADAPTIVE_VERSION,
        confidence=0,
        reason_codes=[],
        fallback_tiers=[],
        latency_us=0,
    )
    accounting.cache = cache.eligible(request, context, True, "", cache_version="initial")
    original = accounting.cache.key
    producer = (
        ModelRegistry.load(cache.settings.models_path)
        .models[0]
        .model_copy(update={"tier": "medium"})
    )
    accounting.model = producer
    assert accounting.rekey_fallback()
    version = (
        CONFIG.policy_version
        + context.provider_config_version
        + ":"
        + producer.name
        + ":"
        + ADAPTIVE_VERSION
        + ":"
        + ADAPTIVE_VERSION
        + ":None"
    )
    expected = cache.eligible(
        request,
        context,
        True,
        "",
        cache_version=version,
        routing_policy="balanced",
        generation_alias="auto",
    )
    assert accounting.cache.key == expected.key != original
    assert not accounting.cache.policy.semantic
    assert accounting.fallback_cache_rekeyed
    with patch.object(
        type(cache.generations), "ready", new_callable=PropertyMock, return_value=False
    ):
        assert not accounting.rekey_fallback()


async def test_ranked_equivalence_rejects_wrong_answer_and_finds_compatible_candidate(
    cache: Any,
) -> None:
    from datetime import UTC, datetime
    from types import SimpleNamespace

    context = replace(cache.test_context, credential_mode="byok", cache_mode="semantic")
    request = ChatRequest(**{**BODY, "messages": [{"role": "user", "content": "What is 2 + 3?"}]})
    result = cache.eligible(request, context, True, "")
    base = record(cache).model_copy(
        update={"context_fingerprint": result.fingerprint, "request_hash": "other"}
    )

    def candidate(source: str, answer: str) -> Any:
        response = base.response.model_copy(deep=True)
        response.choices[0].message.content = answer
        return SimpleNamespace(
            **{
                **base.model_dump(),
                "source_text": source,
                "response": response.model_dump(mode="json"),
                "created_at": datetime.fromtimestamp(base.created, UTC),
                "expires_at": datetime.fromtimestamp(base.expires, UTC),
            }
        )

    wrong_tenant = candidate("2+3", "5")
    wrong_tenant.tenant_id = uuid4()
    ranked = [
        (wrong_tenant, 1.0),
        (candidate("2+2", "4"), 0.99),
        (candidate("2+3", "4"), 0.95),
        (candidate("Calculate 2+3", "5"), 0.61),
    ]
    with (
        patch.object(cache.redis, "command", new=AsyncMock(return_value=None)),
        patch("app.services.cache.CacheRepository.ranked", new=AsyncMock(return_value=ranked)),
    ):
        hit = await cache.lookup(result)
        assert hit.status == "hit_semantic" and hit.match_method == "verified_arithmetic"
        assert hit.candidates_checked == 3 and hit.similarity == 0.61
        assert hit.entry.response.choices[0].message.content == "5"
        shadow = await cache.lookup(
            cache.eligible(request, replace(context, cache_mode="semantic_shadow"), True, "")
        )
        assert shadow.status == "miss" and shadow.shadow_outcome == "would_hit" and not shadow.hit
    assert cache.counters["guard_rejected:arithmetic_answer_mismatch"] == 2
