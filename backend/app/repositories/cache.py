"""Tenant-filtered pgvector operations; every lookup includes scope, context and model space."""

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import Float, Integer, Table, any_, case, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.db.models import CacheEntry, CacheGeneration
from app.services.cache_generations import ZERO_GENERATIONS, GenerationVector


class CacheRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def nearest(
        self,
        tenant: UUID,
        scope: str,
        alias: str,
        fingerprint: str,
        model: str,
        vector: list[float],
        settings: Settings,
        generations: GenerationVector = ZERO_GENERATIONS,
        cache_version: str = "1",
        tags: tuple[str, ...] = (),
    ) -> tuple[CacheEntry, float] | None:
        rows = await self.ranked(
            tenant,
            scope,
            alias,
            fingerprint,
            model,
            vector,
            settings,
            generations,
            cache_version,
            tags,
        )
        return rows[0] if rows else None

    async def ranked(
        self,
        tenant: UUID,
        scope: str,
        alias: str,
        fingerprint: str,
        model: str,
        vector: list[float],
        settings: Settings,
        generations: GenerationVector = ZERO_GENERATIONS,
        cache_version: str = "1",
        tags: tuple[str, ...] = (),
        *,
        limit: int = 1,
        equivalence: str | None = None,
    ) -> list[tuple[CacheEntry, float]]:
        await self.session.execute(
            text(
                "SELECT set_config('hnsw.iterative_scan','strict_order',true), "
                "set_config('hnsw.ef_search',:ef,true), "
                "set_config('hnsw.max_scan_tuples',:max_scan,true), "
                "set_config('statement_timeout',:deadline,true)"
            ),
            {
                "ef": str(settings.cache_hnsw_ef_search),
                "max_scan": str(settings.cache_hnsw_max_scan_tuples),
                "deadline": str(
                    max(
                        1,
                        int(
                            min(
                                settings.cache_lookup_timeout_ms,
                                settings.cache_semantic_vector_timeout_ms,
                            )
                        ),
                    )
                ),
            },
        )
        distance = CacheEntry.embedding.op("OPERATOR(public.<=>)", return_type=Float)(vector)
        query = select(CacheEntry, distance.label("distance")).where(
            CacheEntry.tenant_id == tenant,
            CacheEntry.scope_key == scope,
            CacheEntry.model_alias == alias,
            CacheEntry.context_fingerprint == fingerprint,
            CacheEntry.embedding_model == model,
            CacheEntry.embedding_dimension == 384,
            CacheEntry.expires_at > datetime.now(UTC),
            CacheEntry.generation_global == generations.global_,
            CacheEntry.generation_tenant == generations.tenant,
            CacheEntry.generation_model == generations.model,
            CacheEntry.generation_tags == dict(generations.tags),
            CacheEntry.cache_version == cache_version,
            CacheEntry.tags == list(tags),
        )
        candidates: list[tuple[CacheEntry, float]] = []
        if equivalence is not None:
            matched = await self.session.execute(
                query.where(CacheEntry.equivalence_key == equivalence)
                .order_by(distance)
                .limit(limit)
            )
            candidates.extend((row[0], max(-1.0, min(1.0, 1 - float(row[1])))) for row in matched)
        if len(candidates) < limit:
            nearest = await self.session.execute(query.order_by(distance).limit(limit))
            seen = {entry.id for entry, _ in candidates}
            candidates.extend(
                (row[0], max(-1.0, min(1.0, 1 - float(row[1]))))
                for row in nearest
                if row[0].id not in seen
            )
        return candidates[:limit]

    async def upsert(self, records: list[dict[str, Any]]) -> dict[str, UUID]:
        if not records:
            return {}
        unique = {(r["tenant_id"], r["scope_key"], r["request_hash"]): r for r in records}
        statement = insert(cast(Table, CacheEntry.__table__))
        statement = statement.on_conflict_do_update(
            constraint="uq_cache_request",
            set_={
                name: getattr(statement.excluded, name)
                for name in records[0]
                if name not in ("id", "tenant_id", "scope_key", "request_hash")
            },
        )
        rows = await self.session.execute(
            statement.returning(CacheEntry.request_hash, CacheEntry.id), list(unique.values())
        )
        return {row[0]: row[1] for row in rows}

    async def touch(self, tenant: UUID, identity: UUID, hits: int = 1) -> None:
        await self.session.execute(
            update(CacheEntry)
            .where(CacheEntry.id == identity, CacheEntry.tenant_id == tenant)
            .values(hit_count=CacheEntry.hit_count + hits, last_hit_at=datetime.now(UTC))
        )

    async def cleanup(
        self, batch: int, maximum: int, model_aliases: dict[str, str] | None = None
    ) -> int:
        model_scope = (
            case(model_aliases, value=CacheEntry.model_alias, else_=CacheEntry.model_alias)
            if model_aliases
            else CacheEntry.model_alias
        )
        stale = (
            select(CacheGeneration.id)
            .where(
                or_(
                    (CacheGeneration.scope_type == "global")
                    & (CacheGeneration.generation > CacheEntry.generation_global),
                    (CacheGeneration.tenant_id == CacheEntry.tenant_id)
                    & or_(
                        (CacheGeneration.scope_type == "tenant")
                        & (CacheGeneration.generation > CacheEntry.generation_tenant),
                        (CacheGeneration.scope_type == "model")
                        & (CacheGeneration.scope_value == model_scope)
                        & (CacheGeneration.generation > CacheEntry.generation_model),
                        (CacheGeneration.scope_type == "tag")
                        & (CacheGeneration.scope_value == any_(CacheEntry.tags))
                        & (
                            CacheGeneration.generation
                            > func.coalesce(
                                CacheEntry.generation_tags[CacheGeneration.scope_value].astext.cast(
                                    Integer
                                ),
                                0,
                            )
                        ),
                    ),
                ),
            )
            .correlate(CacheEntry)
            .exists()
        )
        expired = (
            select(CacheEntry.id)
            .where(or_(CacheEntry.expires_at <= datetime.now(UTC), stale))
            .order_by(CacheEntry.expires_at)
            .limit(batch)
            .with_for_update(skip_locked=True)
        )
        result = await self.session.execute(
            delete(CacheEntry).where(CacheEntry.id.in_(expired)).returning(CacheEntry.id)
        )
        count = len(result.all())
        ranked = select(
            CacheEntry.id,
            func.row_number()
            .over(
                partition_by=CacheEntry.tenant_id,
                order_by=(
                    func.coalesce(CacheEntry.last_hit_at, CacheEntry.created_at).desc(),
                    CacheEntry.id,
                ),
            )
            .label("rank"),
        ).subquery()
        victims = (
            select(CacheEntry.id)
            .where(CacheEntry.id.in_(select(ranked.c.id).where(ranked.c.rank > maximum)))
            .limit(batch)
            .with_for_update(skip_locked=True)
        )
        result = await self.session.execute(
            delete(CacheEntry).where(CacheEntry.id.in_(victims)).returning(CacheEntry.id)
        )
        return count + len(result.all())
