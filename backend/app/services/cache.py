"""Opt-in exact/semantic cache orchestration and bounded after-delivery persistence."""

import asyncio
import logging
import math
import time
import zlib
from bisect import bisect_left
from collections import Counter, deque
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol, cast
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import select, text

from app.core.auth import AuthContext
from app.core.config import Settings
from app.db.models import CacheEntry, Tenant
from app.db.session import Database, SessionFactory
from app.observability.context import inc, observe
from app.repositories.cache import CacheRepository
from app.schemas.chat import ChatRequest, NormalizedResponse
from app.services.cache_generations import CacheGenerations, GenerationSnapshot, GenerationVector
from app.services.cache_policy import CachePolicy, keys, parse_tags, policy, storable
from app.services.cache_redis import CacheRedis
from app.services.calibration import warn_mismatch
from app.services.cost import calculate_cost
from app.services.embedding_queue import EmbedderBusy
from app.services.embeddings import (
    Embedder,
    EmbeddingLRU,
    FakeEmbedder,
    SentenceTransformerEmbedder,
)
from app.services.equivalence import (
    Equivalence,
    arithmetic_answer_matches,
    canonical,
    equivalence_key,
)
from app.services.freshness import FreshnessClass, FreshnessClassifier, skip_reason, ttl_seconds
from app.services.match_guards import GuardPipeline, definition_pair, supported_language
from app.services.redis_metrics import RedisMetrics
from app.services.semantic_guard import SemanticGuard
from app.services.verifier import CrossEncoderVerifier, Verifier


class CacheRecord(BaseModel):
    id: UUID
    tenant_id: UUID
    scope_key: str
    model_alias: str
    context_fingerprint: str
    request_hash: str
    source_text: str | None = None
    embedding_model: str
    embedding_dimension: int = 384
    response: NormalizedResponse
    original_cost: Decimal
    original_provider: str
    original_model: str
    original_deployment: str | None = None
    quality_metadata: dict[str, Any] | None = None
    created: float
    expires: float
    source_request_id: UUID
    mode: str
    generation_global: int = 0
    generation_tenant: int = 0
    generation_model: int = 0
    generation_tags: dict[str, int] = {}
    tags: list[str] = []
    cache_version: str = "1"
    freshness_class: FreshnessClass = "stable"
    lexicon_version: str = "legacy"
    ttl_seconds_used: int | None = None

    @classmethod
    def from_row(cls, row: CacheEntry) -> "CacheRecord":
        return cls(
            id=row.id,
            tenant_id=row.tenant_id,
            scope_key=row.scope_key,
            model_alias=row.model_alias,
            context_fingerprint=row.context_fingerprint,
            request_hash=row.request_hash,
            source_text=row.source_text,
            embedding_model=row.embedding_model,
            embedding_dimension=row.embedding_dimension,
            response=NormalizedResponse.model_validate(row.response),
            original_cost=row.original_cost,
            original_provider=row.original_provider,
            original_model=row.original_model,
            original_deployment=row.original_deployment,
            quality_metadata=row.quality_metadata,
            created=row.created_at.timestamp(),
            expires=row.expires_at.timestamp(),
            source_request_id=row.source_request_id,
            mode="semantic",
            generation_global=row.generation_global,
            generation_tenant=row.generation_tenant,
            generation_model=row.generation_model,
            generation_tags=row.generation_tags,
            tags=row.tags,
            cache_version=row.cache_version,
            freshness_class=cast(FreshnessClass, row.freshness_class),
            lexicon_version=row.lexicon_version,
            ttl_seconds_used=row.ttl_seconds_used,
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
    shadow_outcome: str | None = None
    shadow_entry_id: UUID | None = None
    shadow_saved_cost: Decimal | None = None
    generations: GenerationVector = GenerationVector()
    tags: tuple[str, ...] = ()
    cache_version: str = "1"
    tags_valid: bool = True
    freshness_class: FreshnessClass = "stable"
    lexicon_version: str = "legacy"
    ttl_seconds_used: int = 0
    model_ttl: int | None = None
    request_ttl: str = ""
    quality_metadata: dict[str, Any] | None = None
    write_done: asyncio.Future[bool] | None = None
    write_status: str | None = None
    semantic_write_status: str | None = None
    match_method: str | None = None
    candidates_checked: int = 0

    @property
    def shadow(self) -> bool:
        return self.context.cache_mode == "semantic_shadow"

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
        if self.context.credential_mode == "byok":
            result["X-Gateway-Cache-Mode"] = self.context.cache_mode
        if self.reason:
            result["X-Gateway-Cache-Reason"] = self.reason
        if not self.tags_valid:
            result["X-Gateway-Cache-Warning"] = "invalid_cache_tags"
        if self.entry:
            result.update(
                {
                    "X-Gateway-Provider": "cache",
                    "X-Gateway-Model": self.entry.original_model,
                    "X-Gateway-Original-Provider": self.entry.original_provider,
                    "X-Gateway-Provider-Cost": "0",
                    "X-Gateway-Estimated-Savings": str(self.entry.original_cost),
                    "X-Gateway-Deployment": "cache",
                    "X-Gateway-Cache-Age": str(max(0, int(time.time() - self.entry.created))),
                }
            )
        if self.shadow_outcome is not None:
            result["X-Gateway-Semantic-Shadow"] = self.shadow_outcome
        if self.match_method is not None:
            result["X-Gateway-Semantic-Match"] = self.match_method
        if self.candidates_checked:
            result["X-Gateway-Semantic-Candidates"] = str(self.candidates_checked)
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
        verifier: Verifier | None = None,
        model_aliases: dict[str, str] | None = None,
    ) -> None:
        self.sessions, self.settings = sessions, settings
        self.model_aliases = dict(model_aliases or {})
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
        self.generations = CacheGenerations(sessions, settings)
        self.freshness = FreshnessClassifier(year_window=settings.cache_freshness_year_window)
        self.freshness_times: deque[float] = deque(maxlen=4096)
        self.raw_embedder = embedder or (
            FakeEmbedder()
            if settings.cache_embedder == "fake"
            else SentenceTransformerEmbedder(settings)
        )
        self.embedder = EmbeddingLRU(self.raw_embedder, settings.cache_embedding_lru_size)
        self.guard = guard or NoOpMatchGuard()
        self.pair_guards = GuardPipeline(
            disabled=settings.cache_match_guard_disabled,
            overlap=settings.cache_match_guard_overlap,
            profile=settings.cache_match_guard_profile,
        )
        self.semantic_guard = SemanticGuard(settings)
        self.verifier = verifier or (
            CrossEncoderVerifier(
                settings.cache_verifier_model_path,
                workers=settings.cache_verifier_workers,
                queue_size=settings.cache_verifier_queue_size,
            )
            if settings.cache_verifier_enabled
            else None
        )
        self.counters: Counter[str] = Counter()
        self.semantic_times: dict[str, deque[float]] = {
            name: deque(maxlen=1024) for name in ("lookup", "embed", "vector", "match_guard")
        }
        self.vector_tasks: set[asyncio.Task[tuple[CacheRecord, float, bool] | None]] = set()
        self.queue: asyncio.Queue[tuple[str, CacheResult, CacheRecord]] = asyncio.Queue(
            settings.cache_writer_queue_size
        )
        self.writer: asyncio.Task[None] | None = None
        self.cleaner: asyncio.Task[None] | None = None

    async def start(self) -> None:
        warn_mismatch(self.settings.cache_embedding_model, self.pair_guards.version)
        await self.redis.start()
        await self.generations.start()
        try:
            async with self.sessions() as session:
                semantic = await session.scalar(
                    select(Tenant.id)
                    .where(Tenant.cache_mode.in_(("semantic", "semantic_shadow")))
                    .limit(1)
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
        if isinstance(self.verifier, CrossEncoderVerifier):
            try:
                await self.verifier.start()
            except Exception:
                self.counters["verifier_startup_error"] += 1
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

    def capture_generation(
        self, request: ChatRequest, context: AuthContext, alias: str, tags_header: str
    ) -> GenerationSnapshot:
        tags, _ = parse_tags(tags_header)
        return self.generations.capture(context.tenant_id, alias, tags), self.generations.ready

    def eligible(
        self,
        request: ChatRequest,
        context: AuthContext,
        model_cache: bool,
        control: str,
        *,
        tags_header: str = "",
        cache_version: str = "1",
        model_ttl: int | None = None,
        request_ttl: str = "",
        generation_alias: str | None = None,
        generation_snapshot: GenerationSnapshot | None = None,
        routing_policy: str = "",
        tier_hint: str = "",
        quality_profile: str = "unevaluated",
    ) -> CacheResult:
        decision = policy(
            request, context.cache_mode, context.cache_scope, model_cache, control, self.settings
        )
        result = CacheResult(request, context, decision)
        result.model_ttl, result.request_ttl = model_ttl, request_ttl
        result.tags, result.tags_valid = parse_tags(tags_header)
        if not result.tags_valid:
            self.counters["invalid_cache_tags"] += 1
        result.cache_version = cache_version
        alias = generation_alias or request.model
        if alias != request.model:
            self.model_aliases[request.model] = alias
        if generation_snapshot is None:
            generation_snapshot = self.capture_generation(request, context, alias, tags_header)
        result.generations, ready_at_start = generation_snapshot
        if (decision.lookup or decision.store) and not (ready_at_start and self.generations.ready):
            reason = "generation_unavailable"
            decision = result.policy = CachePolicy(False, False, False, reason=reason)
        if decision.reason:
            result.status, result.reason = "skipped", decision.reason
        elif decision.control == "bypass":
            result.status, result.reason = "bypass", "request_bypass"
        elif decision.control == "no-cache":
            result.reason = "request_no_cache"
        if decision.lookup or decision.store:
            self.apply_freshness(result)
            self.counters["freshness:class:" + result.freshness_class] += 1
            self.counters["freshness:policy:" + context.freshness_policy] += 1
            if result.reason in ("freshness_volatile", "freshness_strict"):
                self.counters["freshness:skipped:" + context.freshness_policy] += 1
            decision = result.policy
        if decision.lookup or decision.store:
            try:
                result.key, result.fingerprint = keys(
                    request,
                    context.tenant_id,
                    decision.scope_key,
                    result.generations,
                    result.tags,
                    result.cache_version,
                    routing_policy,
                    tier_hint,
                    quality_profile,
                )
            except ValueError:
                reason = "uncanonicalizable_request"
                result.policy = CachePolicy(False, False, False, reason=reason)
                result.status, result.reason = "skipped", reason
        return result

    def apply_freshness(self, result: CacheResult) -> None:
        began = time.perf_counter()
        previous = (result.freshness_class, result.lexicon_version)
        result.freshness_class = self.freshness.classify(
            "\n".join(m.text for m in result.request.messages)
        )
        self.freshness_times.append((time.perf_counter() - began) * 1_000_000)
        result.lexicon_version = self.freshness.version
        reason = skip_reason(result.freshness_class, result.context.freshness_policy)
        if reason:
            result.policy = replace(result.policy, lookup=False, store=False, reason=reason)
            result.status, result.reason = "skipped", reason
        elif not result.ttl_seconds_used or previous != (
            result.freshness_class,
            result.lexicon_version,
        ):
            result.ttl_seconds_used = ttl_seconds(
                result.context,
                self.settings,
                result.freshness_class,
                result.model_ttl,
                result.request_ttl,
            )

    def freshness_statistics(self) -> dict[str, Any]:
        classes = {
            name: self.counters["freshness:class:" + name]
            for name in ("stable", "semi_volatile", "volatile")
        }
        policies = {
            name: {
                "requests": self.counters["freshness:policy:" + name],
                "skipped": self.counters["freshness:skipped:" + name],
            }
            for name in ("off", "standard", "strict")
        }
        total = sum(classes.values())
        skipped = sum(p["skipped"] for p in policies.values())
        values = sorted(self.freshness_times)
        return {
            "classes": classes,
            "policies": policies,
            "skipped": skipped,
            "skipped_fraction": skipped / total if total else 0,
            "skipped_hit_rate_impact": None,
            "impact_note": (
                "Counterfactual hits are not probed on skipped requests; use paired mixed workload."
            ),
            "lexicon_version": self.freshness.version,
            "classifier_us": {
                "samples": len(values),
                "p50": values[len(values) // 2] if values else None,
                "p95": values[min(len(values) - 1, int(len(values) * 0.95))] if values else None,
            },
        }

    def matches(self, entry: CacheRecord, result: CacheResult, *, exact: bool) -> bool:
        return (
            entry.tenant_id == result.context.tenant_id
            and entry.scope_key == result.policy.scope_key
            and entry.model_alias == result.request.model
            and entry.context_fingerprint == result.fingerprint
            and entry.expires > time.time()
            and (
                not result.ttl_seconds_used or time.time() - entry.created < result.ttl_seconds_used
            )
            and entry.generation_global == result.generations.global_
            and entry.generation_tenant == result.generations.tenant
            and entry.generation_model == result.generations.model
            and entry.generation_tags == dict(result.generations.tags)
            and entry.tags == list(result.tags)
            and entry.cache_version == result.cache_version
            and (not exact or entry.request_hash == result.key)
        )

    async def _read_semantic(self, result: CacheResult) -> tuple[CacheRecord, float, bool] | None:
        assert result.embedding is not None
        byok = result.context.credential_mode == "byok"
        query = result.request.messages[-1].text
        # Deterministic equivalence applies to standalone, unconstrained user questions.
        proof = (
            canonical(query)
            if byok and len(result.request.messages) == 1 and not result.request.response_format
            else None
        )
        async with self.lookup_database.sessions.begin() as session:
            repository = CacheRepository(session)
            args = (
                result.context.tenant_id,
                result.policy.scope_key,
                result.request.model,
                result.fingerprint,
                self.embedder.model_name,
                result.embedding,
                self.settings,
                result.generations,
                result.cache_version,
                result.tags,
            )
            if byok:
                candidates = await repository.ranked(
                    *args, limit=8, equivalence=proof.key if proof else None
                )
            else:
                match = await repository.nearest(*args)
                candidates = [match] if match else []
            if not candidates:
                if byok:
                    result.reason = "no_semantic_candidate"
                return None
            first_rejection: tuple[str | None, float | None, UUID | None] | None = None
            for row, similarity in candidates:
                entry = CacheRecord.from_row(row)
                if not self.matches(entry, result, exact=False):
                    continue
                result.candidates_checked += 1
                result.reason = "not_found"
                result.similarity = None
                result.shadow_entry_id = None
                accepted = await self._check_candidate(result, entry, similarity, proof)
                if accepted:
                    return entry, similarity, entry.request_hash == result.key
                if first_rejection is None:
                    first_rejection = result.reason, result.similarity, result.shadow_entry_id
            if first_rejection is not None:
                result.reason, result.similarity, result.shadow_entry_id = first_rejection
        return None

    async def _check_candidate(
        self, result: CacheResult, entry: CacheRecord, similarity: float, proof: Equivalence | None
    ) -> bool:
        threshold = float(
            result.context.similarity_threshold
            or Decimal(str(self.settings.cache_similarity_threshold))
        )
        exact = entry.request_hash == result.key
        byok = result.context.credential_mode == "byok"
        source = entry.source_text or ""
        query = result.request.messages[-1].text
        equivalent = proof is not None and canonical(source) == proof
        if similarity < self.settings.cache_candidate_threshold and not exact and not equivalent:
            result.similarity = similarity
            result.reason = "below_candidate_threshold"
            return False
        if result.shadow and (similarity >= self.settings.cache_candidate_threshold or equivalent):
            result.shadow_entry_id = entry.id
        if (not exact or (result.shadow and not byok)) and (
            similarity >= self.settings.cache_candidate_threshold or equivalent
        ):
            result.similarity = similarity
            guard_start = time.perf_counter()
            if equivalent and proof is not None:
                # Compare the complete canonical operand/operator or definition subject.
                normalized = (
                    "calculate arithmetic expression " + proof.text
                    if proof.kind == "arithmetic"
                    else "define " + proof.text
                )
                rejection = self.pair_guards.evaluate(normalized, normalized)
                if proof.kind == "arithmetic" and not arithmetic_answer_matches(
                    proof, entry.response.choices[0].message.content or ""
                ):
                    rejection = "arithmetic_answer_mismatch"
            else:
                rejection = (
                    self.pair_guards.evaluate(query, source)
                    if entry.source_text is not None
                    else "missing_source_text"
                )
                if not rejection and byok and not definition_pair(query, source):
                    rejection = "guard_definition_scope"
            self.semantic_times["match_guard"].append((time.perf_counter() - guard_start) * 1000)
            if rejection:
                result.reason = "guard_rejected:" + rejection
                self.counters[result.reason] += 1
                return False
            if (equivalent or similarity >= threshold) and self.verifier is not None:
                reason = await self._verify(query, entry.source_text)
                if reason:
                    result.reason = reason
                    return False
            if not equivalent and similarity < threshold:
                result.reason = "below_accept_threshold"
        if (
            self.matches(entry, result, exact=False)
            and (
                exact
                or equivalent
                or similarity >= max(threshold, self.settings.cache_candidate_threshold)
            )
            and await self.guard.allows(result.request, entry, similarity)
        ):
            if not exact:
                result.match_method = (
                    "verified_" + proof.kind if equivalent and proof else "vector_threshold"
                )
            return True
        return False

    async def _verify(self, left: str, right: str | None) -> str | None:
        assert self.verifier is not None and right is not None
        deadline = (
            asyncio.get_running_loop().time() + self.settings.cache_verifier_timeout_ms / 1000
        )
        try:
            async with asyncio.timeout_at(deadline):
                score = await self.verifier.score(left, right, deadline=deadline)
                reason = (
                    None
                    if math.isfinite(score) and score >= self.settings.cache_verifier_threshold
                    else "verifier_rejected"
                )
        except (EmbedderBusy, asyncio.QueueFull):
            reason = "verifier_busy"
        except TimeoutError:
            reason = "verifier_timeout"
        except asyncio.CancelledError:
            self.counters["verifier_cancelled"] += 1
            raise
        except Exception:
            reason = "verifier_error"
        self.counters[reason or "verifier_accepted"] += 1
        return reason

    async def _lookup_semantic(self, result: CacheResult, deadline: float) -> None:
        loop = asyncio.get_running_loop()
        text = result.request.messages[-1].text
        began = loop.time()
        sample_start = time.perf_counter()
        embed_deadline = min(deadline, began + self.settings.cache_semantic_max_wait_ms / 1000)
        try:
            if began >= embed_deadline:
                raise TimeoutError
            if isinstance(self.raw_embedder, SentenceTransformerEmbedder):
                idle_probe = self.semantic_guard.state == "half_open" and not (
                    self.raw_embedder.pending
                )
                if not idle_probe and not self.embedder.contains(text):
                    self.raw_embedder.admit((embed_deadline - began) * 1000)
            async with asyncio.timeout_at(embed_deadline):
                embedding = await self.embedder.embed(text, deadline=embed_deadline)
                if loop.time() >= embed_deadline:
                    raise TimeoutError
                result.embedding = embedding
        finally:
            self.semantic_times["embed"].append((time.perf_counter() - sample_start) * 1000)

        began = loop.time()
        sample_start = time.perf_counter()
        vector_deadline = min(
            deadline, began + self.settings.cache_semantic_vector_timeout_ms / 1000
        )
        if vector_deadline <= began or len(self.vector_tasks) >= self.settings.cache_db_pool_size:
            raise TimeoutError
        task = asyncio.create_task(self._read_semantic(result), name="semantic-vector-query")
        self.vector_tasks.add(task)

        def completed(done: asyncio.Task[tuple[CacheRecord, float, bool] | None]) -> None:
            self.vector_tasks.discard(done)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(completed)
        try:
            async with asyncio.timeout_at(vector_deadline):
                accepted = await asyncio.shield(task)
                if loop.time() >= vector_deadline:
                    raise TimeoutError
        finally:
            # A cancelled database transaction cleans up on its own bounded task.
            if not task.done():
                task.cancel()
            self.semantic_times["vector"].append((time.perf_counter() - sample_start) * 1000)
        if accepted is not None:
            if result.shadow and not (accepted[2] and result.context.credential_mode == "byok"):
                entry, result.similarity, _ = accepted
                result.shadow_entry_id = entry.id
                result.shadow_saved_cost = entry.original_cost
                result.shadow_outcome = "would_hit"
                result.reason = None
                return
            result.entry, result.similarity, result.read_through = accepted
            result.status = "hit_exact" if result.read_through else "hit_semantic"
            result.reason = None

    async def lookup(self, result: CacheResult) -> CacheResult:
        if not result.policy.lookup:
            return result
        if result.lexicon_version != self.freshness.version:
            self.apply_freshness(result)
            if not result.policy.lookup:
                return result
        loop = asyncio.get_running_loop()
        started = loop.time()
        sample_start = time.perf_counter()
        deadline = started + self.settings.cache_lookup_timeout_ms / 1000
        ticket: int | None = None
        outcome: bool | None = None
        try:
            async with asyncio.timeout_at(deadline):
                exact_started = time.perf_counter()
                try:
                    errors_before = (
                        self.redis.counters["errors"] + self.redis.counters["guard_skipped"]
                    )
                    blob = await self.redis.command("GET", self.redis_key(result.key))
                    if (
                        self.redis.counters["errors"] + self.redis.counters["guard_skipped"]
                        > errors_before
                    ):
                        result.reason = "exact_lookup_error"
                finally:
                    observe("cache_lookup_seconds", time.perf_counter() - exact_started, "exact")
                inc("cache_lookups", "exact", "hit_exact" if blob is not None else "miss")
                if loop.time() >= deadline:
                    raise TimeoutError
                if blob is not None and (
                    not result.shadow or result.context.credential_mode == "byok"
                ):
                    entry = await asyncio.to_thread(
                        decode, blob, self.settings.cache_max_entry_bytes
                    )
                    if self.matches(entry, result, exact=True) and await self.guard.allows(
                        result.request, entry, 1
                    ):
                        if loop.time() >= deadline:
                            raise TimeoutError
                        result.entry, result.status, result.reason = entry, "hit_exact", None
                        return result
                if not result.policy.semantic and result.context.cache_mode in (
                    "semantic",
                    "semantic_shadow",
                ):
                    result.reason = "semantic_context_ineligible"
                if result.policy.semantic:
                    if not supported_language(result.request.messages[-1].text):
                        result.reason = "unsupported_language"
                        self.counters["unsupported_language"] += 1
                        return result
                    result.embedding_attempted = True
                    self.counters["semantic_attempted"] += 1
                    ticket = self.semantic_guard.acquire()
                    if ticket is None:
                        self.counters["semantic_shed"] += 1
                        self.counters["semantic_guard_skips"] += 1
                        result.reason = "embedder_guard_open"
                        return result
                    semantic_started = time.perf_counter()
                    try:
                        await self._lookup_semantic(result, deadline)
                    finally:
                        observe(
                            "cache_lookup_seconds",
                            time.perf_counter() - semantic_started,
                            "semantic",
                        )
                        inc(
                            "cache_lookups",
                            "semantic",
                            "hit_semantic" if result.status == "hit_semantic" else "miss",
                        )
                    self.counters["semantic_completed"] += 1
                    outcome = True
        except TimeoutError:
            outcome = False if self.settings.cache_semantic_guard_count_timeouts else None
            self.counters["lookup_timeouts"] += 1
            result.reason = "lookup_timeout"
            if result.embedding_attempted:
                self.counters["semantic_timed_out"] += 1
        except EmbedderBusy:
            outcome = None
            self.counters["semantic_shed"] += 1
            self.counters["semantic_shed_admission"] += 1
            result.reason = "embedder_busy"
        except asyncio.QueueFull:
            outcome = None
            self.counters["embedder_queue_full"] += 1
            self.counters["semantic_shed"] += 1
            self.counters["semantic_shed_queue_full"] += 1
            result.reason = "embedder_busy"
        except Exception:
            outcome = False
            self.counters["lookup_errors"] += 1
            result.reason = "lookup_error"
            if result.embedding_attempted:
                self.counters["semantic_errored"] += 1
        finally:
            if result.shadow and not result.hit:
                if result.shadow_outcome is None:
                    result.shadow_outcome = (
                        "would_reject:semantic_ineligible"
                        if not result.policy.semantic
                        else "no_candidate"
                        if result.reason in ("not_found", "no_semantic_candidate")
                        else "would_reject:" + str(result.reason)
                    )
                self.counters["shadow:" + result.shadow_outcome] += 1
            if ticket is not None:
                self.semantic_guard.record(ticket, outcome)
            if result.policy.semantic and (result.embedding_attempted or result.entry is None):
                self.semantic_times["lookup"].append((time.perf_counter() - sample_start) * 1000)
        return result

    def enqueue(self, operation: str, result: CacheResult, record: CacheRecord) -> None:
        if operation == "store":
            result.write_status = "queued"
            if result.context.credential_mode == "byok":
                result.write_done = asyncio.get_running_loop().create_future()
        try:
            self.queue.put_nowait((operation, result, record))
        except asyncio.QueueFull:
            self.counters["queue_drops"] += 1
            result.reason = "cache_write_queue_full"
            result.write_status = "queue_full"
            if result.write_done is not None:
                result.write_done.set_result(False)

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
            if delivered and error is None:
                if result.entry.mode == "semantic":
                    self.enqueue("hit", result, result.entry)
                elif (
                    result.context.credential_mode == "byok"
                    and result.policy.semantic
                    and result.policy.store
                    and result.status == "hit_exact"
                ):
                    # Promote a compatible exact answer without another generation call.
                    self.enqueue(
                        "store",
                        result,
                        result.entry.model_copy(
                            update={
                                "mode": "semantic",
                                "source_text": result.request.messages[-1].text,
                                "embedding_model": self.embedder.model_name,
                            }
                        ),
                    )
            return
        if not result.policy.store:
            result.write_status = "not_requested"
            return
        self.apply_freshness(result)
        if not result.policy.store:
            result.write_status = "excluded:" + str(result.reason)
            return
        if error is not None or not delivered:
            result.reason = "response_error" if error is not None else "response_incomplete"
            result.write_status = "excluded:" + result.reason
            return
        if response is None:
            result.reason = "response_incomplete"
            result.write_status = "excluded:response_incomplete"
            return
        reason = storable(response, self.settings.cache_max_entry_bytes)
        if reason or producer is None or not producer.cache:
            result.reason = reason or "producer_cache_disabled"
            result.write_status = "excluded:" + result.reason
            return
        now = time.time()
        record = CacheRecord(
            id=uuid4(),
            tenant_id=result.context.tenant_id,
            scope_key=result.policy.scope_key,
            model_alias=result.request.model,
            context_fingerprint=result.fingerprint,
            request_hash=result.key,
            source_text=result.request.messages[-1].text if result.policy.semantic else None,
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
            quality_metadata=result.quality_metadata,
            created=now,
            expires=now + result.ttl_seconds_used,
            source_request_id=source_id,
            mode="semantic" if result.policy.semantic else "exact",
            generation_global=result.generations.global_,
            generation_tenant=result.generations.tenant,
            generation_model=result.generations.model,
            generation_tags=dict(result.generations.tags),
            tags=list(result.tags),
            cache_version=result.cache_version,
            freshness_class=result.freshness_class,
            lexicon_version=result.lexicon_version,
            ttl_seconds_used=result.ttl_seconds_used,
        )
        self.enqueue("store", result, record)

    async def _store_embedding(self, result: CacheResult) -> None:
        text = result.request.messages[-1].text
        if not supported_language(text):
            return
        await asyncio.sleep(0)
        if not self.embedder.contains(text):
            if result.reason == "lookup_timeout" or self.semantic_guard.state != "closed":
                return
            if isinstance(self.raw_embedder, SentenceTransformerEmbedder):
                if self.raw_embedder.pending:
                    return
                try:
                    self.raw_embedder.admit(self.settings.cache_semantic_max_wait_ms)
                except EmbedderBusy:
                    return
        try:
            budget = self.settings.cache_semantic_max_wait_ms / 1000
            async with asyncio.timeout(budget):
                if isinstance(self.raw_embedder, SentenceTransformerEmbedder):
                    result.embedding = await self.embedder.embed(
                        text, deadline=asyncio.get_running_loop().time() + budget, background=True
                    )
                else:
                    result.embedding = await self.embedder.embed(text)
        except Exception:
            self.counters["store_embedding_errors"] += 1

    async def _persist(self, batch: list[tuple[str, CacheResult, CacheRecord]]) -> None:
        records: list[dict[str, Any]] = []
        for operation, result, record in batch:
            if operation == "store" and record.mode == "semantic" and result.policy.semantic:
                if result.embedding is None:
                    await self._store_embedding(result)
                if result.embedding is not None:
                    result.semantic_write_status = "vector_queued"
                    records.append(
                        {
                            "id": record.id,
                            "tenant_id": record.tenant_id,
                            "scope_key": record.scope_key,
                            "model_alias": record.model_alias,
                            "context_fingerprint": record.context_fingerprint,
                            "request_hash": record.request_hash,
                            "source_text": record.source_text,
                            "equivalence_key": equivalence_key(record.source_text),
                            "generation_global": record.generation_global,
                            "generation_tenant": record.generation_tenant,
                            "generation_model": record.generation_model,
                            "generation_tags": record.generation_tags,
                            "tags": record.tags,
                            "cache_version": record.cache_version,
                            "freshness_class": record.freshness_class,
                            "lexicon_version": record.lexicon_version,
                            "ttl_seconds_used": record.ttl_seconds_used,
                            "embedding_model": record.embedding_model,
                            "embedding_dimension": 384,
                            "embedding": result.embedding,
                            "response": record.response.model_dump(mode="json"),
                            "prompt_tokens": record.response.usage.prompt_tokens,
                            "completion_tokens": record.response.usage.completion_tokens,
                            "original_cost": record.original_cost,
                            "original_provider": record.original_provider,
                            "original_model": record.original_model,
                            "quality_metadata": record.quality_metadata,
                            "original_deployment": record.original_deployment,
                            "created_at": datetime.fromtimestamp(record.created, UTC),
                            "expires_at": datetime.fromtimestamp(record.expires, UTC),
                            "size_bytes": len(record.response.model_dump_json().encode()),
                            "source_request_id": record.source_request_id,
                        }
                    )
                else:
                    self.counters["semantic_store_skipped"] += 1
                    result.semantic_write_status = "embedding_unavailable"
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
                for _, result, _ in batch:
                    if result.semantic_write_status == "vector_queued":
                        result.semantic_write_status = "vector_stored"
            except Exception:
                self.counters["writer_db_errors"] += 1
                for _, result, _ in batch:
                    if result.semantic_write_status == "vector_queued":
                        result.semantic_write_status = "vector_write_failed"
        # Publish semantic Redis records only after upsert resolves the canonical ID.
        # A concurrent hit must reference the persisted row for hit accounting.
        writes = {
            record.request_hash: record
            for operation, result, record in batch
            if operation == "store" or (result.read_through and result.policy.store)
        }
        if writes:
            failed = await self._write_exact(list(writes.values()))
            for operation, result, record in batch:
                if (
                    operation == "store"
                    and result.write_done is not None
                    and not result.write_done.done()
                ):
                    result.write_done.set_result(record.request_hash not in failed)

    async def _write_exact(self, records: list[CacheRecord]) -> set[str]:
        blobs = await asyncio.to_thread(lambda: [encode(record) for record in records])
        commands = []
        identities = []
        now = time.time()
        for record, blob in zip(records, blobs, strict=True):
            ttl = math.ceil(record.expires - now)
            if ttl > 0:
                identities.append(record.request_hash)
                commands.append(
                    self.redis.command("SETEX", self.redis_key(record.request_hash), ttl, blob)
                )
        outcomes = await asyncio.gather(*commands)
        failed = {
            identity
            for identity, outcome in zip(identities, outcomes, strict=True)
            if outcome is None
        }
        self.counters["writer_redis_errors"] += len(failed)
        return failed

    async def _write_loop(self) -> None:
        while True:
            batch = [await self.queue.get()]
            while len(batch) < self.settings.cache_writer_batch_size:
                try:
                    batch.append(self.queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            try:
                began = time.perf_counter()
                await self._persist(batch)
            except Exception:
                inc("batch_insert_failures", "cache")
                self.counters["writer_errors"] += len(batch)
            finally:
                for _, result, _ in batch:
                    if result.write_done is not None and not result.write_done.done():
                        result.write_done.set_result(False)
                observe("batch_insert_seconds", time.perf_counter() - began, "cache")
                for _ in batch:
                    self.queue.task_done()

    async def _cleanup_loop(self) -> None:
        while True:
            await asyncio.sleep(self.settings.cache_cleanup_interval)
            try:
                async with asyncio.timeout(self.settings.cache_cleanup_timeout_seconds):
                    async with self.sessions.begin() as session:
                        await session.execute(
                            text("SELECT set_config('statement_timeout',:ms,true)"),
                            {
                                "ms": str(
                                    max(1, int(self.settings.cache_cleanup_timeout_seconds * 1000))
                                )
                            },
                        )
                        self.counters["evicted_rows"] += await CacheRepository(session).cleanup(
                            self.settings.cache_cleanup_batch_size,
                            self.settings.cache_max_entries_per_tenant,
                            self.model_aliases,
                        )
            except Exception:
                self.counters["cleanup_errors"] += 1

    async def flush(self) -> None:
        await self.queue.join()

    def performance(self, *, raw: bool = False) -> dict[str, Any]:
        stages = dict(self.semantic_times)
        embedder = self.raw_embedder
        if isinstance(embedder, SentenceTransformerEmbedder):
            stages["queue_wait"] = embedder.scheduler.queue_wait_ms
            stages["inference"] = embedder.scheduler.inference_ms
            stages["inference_cpu"] = embedder.scheduler.inference_cpu_ms
        results: dict[str, Any] = {}
        for stage, samples in stages.items():
            values = sorted(samples)
            size = len(values)
            results[stage] = {
                "samples": size,
                "p50_ms": values[size // 2] if size else None,
                "p95_ms": values[min(size - 1, int(size * 0.95))] if size else None,
                "max_ms": values[-1] if size else None,
            }
            if raw:
                results[stage]["values_ms"] = list(samples)
        bounds = (2, 5, 10, 20, 40, 75, 150)
        buckets = [0] * (len(bounds) + 1)
        for value in self.semantic_times["lookup"]:
            buckets[bisect_left(bounds, value)] += 1
        attempted = self.counters["semantic_attempted"]
        return {
            "stages": results,
            "lookup_histogram": {"upper_bounds_ms": bounds, "counts": buckets},
            "attempted": attempted,
            "completed": self.counters["semantic_completed"],
            "shed": self.counters["semantic_shed"],
            "shed_rate": self.counters["semantic_shed"] / attempted if attempted else 0,
            "shed_reasons": {
                "guard_open": self.counters["semantic_guard_skips"],
                "admission_busy": self.counters["semantic_shed_admission"],
                "queue_full": self.counters["semantic_shed_queue_full"],
            },
            "per_guard_rejections": {
                "guard_" + name: self.counters["guard_rejected:guard_" + name]
                for name in self.pair_guards.names
            },
            "verifier_outcomes": {
                name: self.counters["verifier_" + name]
                for name in ("accepted", "rejected", "busy", "timeout", "error", "cancelled")
            },
            "embedding_workers": embedder.workers
            if isinstance(embedder, SentenceTransformerEmbedder)
            else 0,
            "timed_out": self.counters["semantic_timed_out"],
            "errored": self.counters["semantic_errored"],
            "store_skipped": self.counters["semantic_store_skipped"],
            "queue_depth": embedder.scheduler.queued
            if isinstance(embedder, SentenceTransformerEmbedder)
            else 0,
            "embedding": dict(embedder.scheduler.counters)
            if isinstance(embedder, SentenceTransformerEmbedder)
            else {},
            "guard_state": self.semantic_guard.state,
            "guard_open_time_fraction": self.semantic_guard.open_fraction(),
            "embedding_service_ewma_ms_per_text": embedder.scheduler.service_ms
            if isinstance(embedder, SentenceTransformerEmbedder)
            else None,
            "embedding_measured_ms_per_text": list(embedder.scheduler.per_text_ms)
            if isinstance(embedder, SentenceTransformerEmbedder)
            else [],
            "guard_retry_after_ms": max(
                0.0, self.semantic_guard.reopen_at - self.semantic_guard.clock()
            )
            * 1000,
        }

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
        values = (
            sorted(self.raw_embedder.scheduler.latencies)
            if isinstance(self.raw_embedder, SentenceTransformerEmbedder)
            else []
        )
        return {
            "freshness": self.freshness_statistics(),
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
                "semantic": self.performance(),
            },
        }

    async def close(self) -> None:
        await self.generations.close()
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
        if isinstance(self.verifier, CrossEncoderVerifier):
            await self.verifier.close()
        if self.vector_tasks:
            await asyncio.gather(*self.vector_tasks, return_exceptions=True)
        await self.redis.close()
        await self.lookup_database.close()
