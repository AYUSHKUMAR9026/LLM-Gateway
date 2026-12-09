"""Opt-in exact/semantic cache orchestration and bounded after-delivery persistence."""

import asyncio
import logging
import math
import time
import zlib
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import select, text

from app.core.auth import AuthContext
from app.core.config import Settings
from app.db.models import CacheEntry, Tenant
from app.db.session import Database, SessionFactory
from app.repositories.cache import CacheRepository
from app.schemas.chat import ChatRequest, NormalizedResponse
from app.services.cache_policy import CachePolicy, keys, policy, storable
from app.services.cache_redis import CacheRedis
from app.services.cost import calculate_cost
from app.services.embeddings import (
    Embedder,
    EmbeddingLRU,
    FakeEmbedder,
    SentenceTransformerEmbedder,
)
from app.services.redis_metrics import RedisMetrics


class CacheRecord(BaseModel):
    id: UUID
    tenant_id: UUID
    scope_key: str
    model_alias: str
    context_fingerprint: str
    request_hash: str
    embedding_model: str
    embedding_dimension: int = 384
    response: NormalizedResponse
    original_cost: Decimal
    original_provider: str
    original_model: str
    original_deployment: str | None = None
    created: float
    expires: float
    source_request_id: UUID
    mode: str

    @classmethod
    def from_row(cls, row: CacheEntry) -> "CacheRecord":
        return cls(
            id=row.id,
            tenant_id=row.tenant_id,
            scope_key=row.scope_key,
            model_alias=row.model_alias,
            context_fingerprint=row.context_fingerprint,
            request_hash=row.request_hash,
            embedding_model=row.embedding_model,
            embedding_dimension=row.embedding_dimension,
            response=NormalizedResponse.model_validate(row.response),
            original_cost=row.original_cost,
            original_provider=row.original_provider,
            original_model=row.original_model,
            original_deployment=row.original_deployment,
            created=row.created_at.timestamp(),
            expires=row.expires_at.timestamp(),
            source_request_id=row.source_request_id,
            mode="semantic",
        )


class MatchGuard(Protocol):
    async def allows(self, request: ChatRequest, entry: CacheRecord, similarity: float) -> bool: ...


class NoOpMatchGuard:
    async def allows(self, request: ChatRequest, entry: CacheRecord, similarity: float) -> bool:
        return True


@dataclass
class CacheResult:
    request: ChatRequest
    context: AuthContext
    policy: CachePolicy
    key: str = ""
    fingerprint: str = ""
    status: str = "miss"
    reason: str | None = "not_found"
    entry: CacheRecord | None = None
    similarity: float | None = None
    embedding: list[float] | None = None
    embedding_attempted: bool = False
    read_through: bool = False

    @property
    def hit(self) -> bool:
        return self.entry is not None

    def headers(self) -> dict[str, str]:
        result = {
            "X-Gateway-Cache": {
                "hit_exact": "hit-exact",
                "hit_semantic": "hit-semantic",
                "skipped": "skip",
            }.get(self.status, self.status)
        }
        if self.status == "skipped" and self.reason:
            result["X-Gateway-Cache-Reason"] = self.reason
        if self.entry:
            result.update(
                {
                    "X-Gateway-Provider": "cache",
                    "X-Gateway-Model": "cache",
                    "X-Gateway-Deployment": "cache",
                    "X-Gateway-Cache-Age": str(max(0, int(time.time() - self.entry.created))),
                }
            )
        if self.similarity is not None:
            result["X-Gateway-Cache-Similarity"] = f"{self.similarity:.8f}"
        return result


def decode(blob: bytes, maximum: int) -> CacheRecord:
    decoder = zlib.decompressobj()
    content = decoder.decompress(blob, maximum + 8193)
    if not decoder.eof or decoder.unconsumed_tail or len(content) > maximum + 8192:
        raise ValueError("Cache payload exceeds bounded decode size or is incomplete")
    return CacheRecord.model_validate_json(content)


def encode(record: CacheRecord) -> bytes:
    return zlib.compress(record.model_dump_json().encode())


class CacheService:
    def __init__(
        self,
        sessions: SessionFactory,
        settings: Settings,
        metrics: RedisMetrics,
        embedder: Embedder | None = None,
        guard: MatchGuard | None = None,
    ) -> None:
        self.sessions, self.settings = sessions, settings
        self.lookup_database = Database(
            settings.model_copy(
                update={
                    "db_pool_size": settings.cache_db_pool_size,
                    "db_max_overflow": 0,
                }
            )
        )
        self._warm_lock = asyncio.Lock()
        self._warmed = False
        self.redis = CacheRedis(settings, metrics)
        self.raw_embedder = embedder or (
            FakeEmbedder()
            if settings.cache_embedder == "fake"
            else SentenceTransformerEmbedder(settings)
        )
        self.embedder = EmbeddingLRU(self.raw_embedder, settings.cache_embedding_lru_size)
        self.guard = guard or NoOpMatchGuard()
        self.counters: Counter[str] = Counter()
        self.queue: asyncio.Queue[tuple[str, CacheResult, CacheRecord]] = asyncio.Queue(
            settings.cache_writer_queue_size
        )
        self.writer: asyncio.Task[None] | None = None
        self.cleaner: asyncio.Task[None] | None = None

    async def start(self) -> None:
        await self.redis.start()
        try:
            async with self.sessions() as session:
                semantic = await session.scalar(
                    select(Tenant.id).where(Tenant.cache_mode == "semantic").limit(1)
                )
            if semantic is not None:
                await self.warm_lookup_pool()
        except Exception:
            self.counters["lookup_startup_errors"] += 1
        if isinstance(self.raw_embedder, SentenceTransformerEmbedder):
            try:
                await self.raw_embedder.start()
            except Exception:
                self.counters["embedder_startup_errors"] += 1
                logging.getLogger("gateway").warning("embedding_model_unavailable")
        self.writer = asyncio.create_task(self._write_loop(), name="cache-writer")
        self.cleaner = asyncio.create_task(self._cleanup_loop(), name="cache-cleanup")

    async def warm_lookup_pool(self) -> None:
        async with self._warm_lock:
            if self._warmed:
                return
            connections = []
            try:
                for _ in range(self.settings.cache_db_pool_size):
                    connection = await self.lookup_database.engine.connect()
                    connections.append(connection)
                await asyncio.gather(
                    *(connection.execute(text("SELECT 1")) for connection in connections)
                )
                self._warmed = True
            except Exception:
                self.counters["lookup_pool_warm_errors"] += 1
            finally:
                await asyncio.gather(*(connection.close() for connection in connections))

    def redis_key(self, key: str) -> str:
        return self.settings.cache_redis_prefix + ":" + key

    def eligible(
        self, request: ChatRequest, context: AuthContext, model_cache: bool, control: str
    ) -> CacheResult:
        decision = policy(
            request, context.cache_mode, context.cache_scope, model_cache, control, self.settings
        )
        result = CacheResult(request, context, decision)
        if decision.reason:
            result.status, result.reason = "skipped", decision.reason
        elif decision.control == "bypass":
            result.status, result.reason = "bypass", "request_bypass"
        elif decision.control == "no-cache":
            result.reason = "request_no_cache"
        if decision.lookup or decision.store:
            try:
                result.key, result.fingerprint = keys(
                    request, context.tenant_id, decision.scope_key
                )
            except ValueError:
                reason = "uncanonicalizable_request"
                result.policy = CachePolicy(False, False, False, reason=reason)
                result.status, result.reason = "skipped", reason
        return result

    def matches(self, entry: CacheRecord, result: CacheResult, *, exact: bool) -> bool:
        return (
            entry.tenant_id == result.context.tenant_id
            and entry.scope_key == result.policy.scope_key
            and entry.model_alias == result.request.model
            and entry.context_fingerprint == result.fingerprint
            and entry.expires > time.time()
            and (not exact or entry.request_hash == result.key)
        )

    async def lookup(self, result: CacheResult) -> CacheResult:
        if not result.policy.lookup:
            return result
        try:
            async with asyncio.timeout(self.settings.cache_lookup_timeout_ms / 1000):
                blob = await self.redis.command("GET", self.redis_key(result.key))
                if blob is not None:
                    entry = await asyncio.to_thread(
                        decode, blob, self.settings.cache_max_entry_bytes
                    )
                    if self.matches(entry, result, exact=True) and await self.guard.allows(
                        result.request, entry, 1
                    ):
                        result.entry, result.status, result.reason = entry, "hit_exact", None
                        return result
                if result.policy.semantic:
                    result.embedding_attempted = True
                    result.embedding = await self.embedder.embed(result.request.messages[-1].text)
                    async with self.lookup_database.sessions.begin() as session:
                        match = await CacheRepository(session).nearest(
                            result.context.tenant_id,
                            result.policy.scope_key,
                            result.request.model,
                            result.fingerprint,
                            self.embedder.model_name,
                            result.embedding,
                            self.settings,
                        )
                        if match:
                            row, similarity = match
                            entry = CacheRecord.from_row(row)
                            threshold = float(
                                result.context.similarity_threshold
                                or Decimal(str(self.settings.cache_similarity_threshold))
                            )
                            exact = entry.request_hash == result.key
                            if (
                                self.matches(entry, result, exact=False)
                                and (exact or similarity >= threshold)
                                and await self.guard.allows(result.request, entry, similarity)
                            ):
                                accepted = (entry, similarity, exact)
                            else:
                                accepted = None
                        else:
                            accepted = None
                    if accepted is not None:
                        result.entry, result.similarity, result.read_through = accepted
                        result.status = "hit_exact" if result.read_through else "hit_semantic"
                        result.reason = None
        except TimeoutError:
            self.counters["lookup_timeouts"] += 1
            result.reason = "lookup_timeout"
        except asyncio.QueueFull:
            self.counters["embedder_queue_full"] += 1
            result.reason = "embedder_queue_full"
        except Exception:
            self.counters["lookup_errors"] += 1
            result.reason = "lookup_error"
        return result

    def enqueue(self, operation: str, result: CacheResult, record: CacheRecord) -> None:
        try:
            self.queue.put_nowait((operation, result, record))
        except asyncio.QueueFull:
            self.counters["queue_drops"] += 1

    def delivered(
        self,
        result: CacheResult,
        response: NormalizedResponse | None,
        source_id: UUID,
        producer: Any,
        delivered: bool,
        error: BaseException | None,
    ) -> None:
        if result.entry:
            if delivered and error is None and result.entry.mode == "semantic":
                self.enqueue("hit", result, result.entry)
            return
        if not result.policy.store:
            return
        if error is not None or not delivered:
            result.reason = "response_error" if error is not None else "response_incomplete"
            return
        if response is None:
            result.reason = "response_incomplete"
            return
        reason = storable(response, self.settings.cache_max_entry_bytes)
        if reason or producer is None or not producer.cache:
            result.reason = reason or "producer_cache_disabled"
            return
        now = time.time()
        record = CacheRecord(
            id=uuid4(),
            tenant_id=result.context.tenant_id,
            scope_key=result.policy.scope_key,
            model_alias=result.request.model,
            context_fingerprint=result.fingerprint,
            request_hash=result.key,
            embedding_model=self.embedder.model_name,
            response=response,
            original_cost=calculate_cost(
                response.usage.prompt_tokens,
                response.usage.completion_tokens,
                producer.input_price_per_1m,
                producer.output_price_per_1m,
            ),
            original_provider=producer.provider,
            original_model=producer.upstream_model,
            original_deployment=producer.deployment_id,
            created=now,
            expires=now
            + (result.context.cache_ttl_seconds or self.settings.cache_default_ttl_seconds),
            source_request_id=source_id,
            mode=result.context.cache_mode if result.policy.semantic else "exact",
        )
        self.enqueue("store", result, record)

    async def _persist(self, batch: list[tuple[str, CacheResult, CacheRecord]]) -> None:
        records: list[dict[str, Any]] = []
        for operation, result, record in batch:
            if operation == "store" and record.mode == "semantic" and result.policy.semantic:
                if not result.embedding_attempted:
                    result.embedding_attempted = True
                    try:
                        async with asyncio.timeout(self.settings.cache_lookup_timeout_ms / 1000):
                            result.embedding = await self.embedder.embed(
                                result.request.messages[-1].text
                            )
                    except Exception:
                        self.counters["store_embedding_errors"] += 1
                if result.embedding is not None:
                    records.append(
                        {
                            "id": record.id,
                            "tenant_id": record.tenant_id,
                            "scope_key": record.scope_key,
                            "model_alias": record.model_alias,
                            "context_fingerprint": record.context_fingerprint,
                            "request_hash": record.request_hash,
                            "embedding_model": record.embedding_model,
                            "embedding_dimension": 384,
                            "embedding": result.embedding,
                            "response": record.response.model_dump(mode="json"),
                            "prompt_tokens": record.response.usage.prompt_tokens,
                            "completion_tokens": record.response.usage.completion_tokens,
                            "original_cost": record.original_cost,
                            "original_provider": record.original_provider,
                            "original_model": record.original_model,
                            "original_deployment": record.original_deployment,
                            "created_at": datetime.fromtimestamp(record.created, UTC),
                            "expires_at": datetime.fromtimestamp(record.expires, UTC),
                            "size_bytes": len(record.response.model_dump_json().encode()),
                            "source_request_id": record.source_request_id,
                        }
                    )
        if records or any(op == "hit" and record.mode == "semantic" for op, _, record in batch):
            try:
                async with self.sessions.begin() as session:
                    repository = CacheRepository(session)
                    identities = await repository.upsert(records)
                    hits: Counter[tuple[UUID, UUID]] = Counter()
                    for operation, _, record in batch:
                        record.id = identities.get(record.request_hash, record.id)
                        if operation == "hit" and record.mode == "semantic":
                            hits[(record.tenant_id, record.id)] += 1
                    for (tenant, identity), count in hits.items():
                        await repository.touch(tenant, identity, count)
            except Exception:
                self.counters["writer_db_errors"] += 1
        for operation, result, record in batch:
            if operation == "store" or (result.read_through and result.policy.store):
                ttl = math.ceil(record.expires - time.time())
                if ttl > 0:
                    blob = await asyncio.to_thread(encode, record)
                    if (
                        await self.redis.command(
                            "SETEX", self.redis_key(record.request_hash), ttl, blob
                        )
                        is None
                    ):
                        self.counters["writer_redis_errors"] += 1

    async def _write_loop(self) -> None:
        while True:
            batch = [await self.queue.get()]
            while len(batch) < self.settings.cache_writer_batch_size:
                try:
                    batch.append(self.queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            try:
                await self._persist(batch)
            except Exception:
                self.counters["writer_errors"] += len(batch)
            finally:
                for _ in batch:
                    self.queue.task_done()

    async def _cleanup_loop(self) -> None:
        while True:
            await asyncio.sleep(self.settings.cache_cleanup_interval)
            try:
                async with self.sessions.begin() as session:
                    self.counters["evicted_rows"] += await CacheRepository(session).cleanup(
                        self.settings.cache_cleanup_batch_size,
                        self.settings.cache_max_entries_per_tenant,
                    )
            except Exception:
                self.counters["cleanup_errors"] += 1

    async def flush(self) -> None:
        await self.queue.join()

    async def statistics(
        self, tenant: UUID | None, model: str | None, start: datetime | None, end: datetime | None
    ) -> dict[str, Any]:
        count = size = 0
        cursor = 0
        complete = True
        # Admin-only inventory; no scans or metadata reads are added to chat requests.
        while True:
            scanned = await self.redis.command(
                "SCAN", cursor, "MATCH", self.redis_key("*"), "COUNT", 100
            )
            if scanned is None:
                complete = False
                break
            cursor, names = scanned
            for name in names:
                blob = await self.redis.command("GET", name)
                if blob is None:
                    continue
                try:
                    row = await asyncio.to_thread(decode, blob, self.settings.cache_max_entry_bytes)
                except Exception:
                    continue
                if (
                    row.mode == "exact"
                    and row.expires > time.time()
                    and (tenant is None or row.tenant_id == tenant)
                    and (model is None or row.model_alias == model)
                    and (start is None or row.created >= start.timestamp())
                    and (end is None or row.created < end.timestamp())
                ):
                    count += 1
                    size += len(row.response.model_dump_json().encode())
            if not cursor:
                break
        values = sorted(getattr(self.raw_embedder, "latencies", []))
        return {
            "exact_only_storage": {
                "entry_count": count,
                "total_size_bytes": size,
                "inventory_complete": complete,
            },
            "process": {
                **self.counters,
                "redis": dict(self.redis.counters),
                "writer_queue_depth": self.queue.qsize(),
                "embedder_queue_depth": getattr(self.raw_embedder, "pending", 0),
                "embedder_latency_p50_ms": values[len(values) // 2] if values else None,
                "embedder_latency_p95_ms": values[min(len(values) - 1, int(len(values) * 0.95))]
                if values
                else None,
            },
        }

    async def close(self) -> None:
        try:
            await asyncio.wait_for(self.flush(), self.settings.cache_shutdown_timeout)
        except TimeoutError:
            self.counters["shutdown_drops"] += self.queue.qsize()
        for task in (self.writer, self.cleaner):
            if task:
                task.cancel()
        await asyncio.gather(*(t for t in (self.writer, self.cleaner) if t), return_exceptions=True)
        if isinstance(self.raw_embedder, SentenceTransformerEmbedder):
            await self.raw_embedder.close()
        await self.redis.close()
        await self.lookup_database.close()
