import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from sqlalchemy import func, select, text

from alembic import command
from app.core.config import Settings
from app.db.models import CacheEntry, Tenant
from app.db.session import Database
from app.repositories.cache import CacheRepository


def test_cache_migration_round_trip(settings: Settings) -> None:
    schema = "migration_" + uuid4().hex
    config = settings.model_copy(update={"db_schema": schema})

    async def schema_action(create: bool) -> None:
        db = Database(config)
        try:
            async with db.engine.begin() as connection:
                await connection.execute(
                    text(
                        f'CREATE SCHEMA "{schema}"' if create else f'DROP SCHEMA "{schema}" CASCADE'
                    )
                )
        finally:
            await db.close()

    asyncio.run(schema_action(True))
    from unittest.mock import patch

    alembic = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    try:
        with patch.dict(
            os.environ,
            {"DB_SCHEMA": schema, "DATABASE_URL": settings.database_url.get_secret_value()},
        ):
            command.upgrade(alembic, "head")
            command.downgrade(alembic, "0004")
            command.upgrade(alembic, "head")
            command.downgrade(alembic, "base")
    finally:
        asyncio.run(schema_action(False))


async def test_filtered_ann_recall_and_cleanup(settings: Settings) -> None:
    db = Database(settings)
    # Recall assertions need enough time for the 9,500 closer distractors on shared CI.
    lookup_settings = settings.model_copy(
        update={"cache_lookup_timeout_ms": 1000, "cache_semantic_vector_timeout_ms": 1000}
    )
    ids = [uuid4() for _ in range(20)]
    try:
        async with db.sessions.begin() as session:
            session.add_all(
                Tenant(id=identity, name="ANN", slug="ann-" + str(identity)) for identity in ids
            )
        # Every distractor is closer to the probe than any of the small tenant's rows.
        async with db.sessions.begin() as session:
            for tenant in ids:
                small_tenant = tenant == ids[-1]
                await session.execute(
                    text("""
                    INSERT INTO cache_entries (id, tenant_id, scope_key, model_alias,
                        context_fingerprint,
                        request_hash, embedding_model, embedding_dimension, embedding, response,
                        prompt_tokens, completion_tokens, original_cost, original_provider,
                        original_model,
                        expires_at, size_bytes, source_request_id)
                    SELECT md5(CAST(:tenant AS text) || g.i)::uuid, CAST(:tenant AS uuid),
                        '', 'ann', 'ctx',
                        'ann-'||g.i, 'synthetic', 384,
                        ARRAY(SELECT CASE WHEN j = 1 THEN 1.0
                            ELSE random() * CAST(:spread AS double precision) + g.i*0
                            END FROM generate_series(1,384) j)
                        ::public.vector(384),
                        '{}'::jsonb, 1, 1, 0, 'mock', 'echo', now()+interval '1 day', 100,
                        CAST(:tenant AS uuid)
                    FROM generate_series(1,CAST(:count AS integer)) g(i)
                """),
                    {
                        "tenant": str(tenant),
                        "spread": 1.0 if small_tenant else 0.001,
                        "count": 5 if small_tenant else 500,
                    },
                )
        async with db.sessions.begin() as session:
            await session.execute(text("ANALYZE cache_entries"))
            await session.execute(text("SET LOCAL enable_seqscan=off"))
            await session.execute(text("SET LOCAL enable_bitmapscan=off"))
            await session.execute(text("SET LOCAL enable_sort=off"))
            probe = [1.0, *([0.0] * 383)]
            plan = await session.execute(
                text(
                    "EXPLAIN SELECT id FROM cache_entries WHERE tenant_id=CAST(:tenant AS uuid) "
                    "ORDER BY embedding OPERATOR(public.<=>) CAST(:vector AS public.vector) LIMIT 1"
                ),
                {"tenant": str(ids[-1]), "vector": str(probe)},
            )
            assert "ix_cache_embedding" in str(plan.all())
            found = await CacheRepository(session).nearest(
                ids[-1], "", "ann", "ctx", "synthetic", probe, lookup_settings
            )
            assert found is not None and found[0].tenant_id == ids[-1]
            assert found[1] < 0.5
            target_id = found[0].id
            await session.execute(text("SET LOCAL enable_indexscan=off"))
            await session.execute(text("SET LOCAL enable_seqscan=on"))
            await session.execute(text("SET LOCAL enable_sort=on"))
            oracle = await session.scalar(
                select(CacheEntry.id)
                .where(CacheEntry.tenant_id == ids[-1])
                .order_by(CacheEntry.embedding.op("OPERATOR(public.<=>)")(probe))
                .limit(1)
            )
            assert oracle == target_id
        async with db.sessions.begin() as session:
            # Expired rows and LRU excess are both removed in bounded batches.
            target = await session.get(CacheEntry, target_id)
            assert target is not None
            target.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            target.last_hit_at = datetime.now(UTC)
        async with db.sessions.begin() as session:
            assert await CacheRepository(session).cleanup(10000, 2) == 9465
            assert await session.scalar(select(func.count()).select_from(CacheEntry)) == 40
            assert await CacheRepository(session).upsert([]) == {}
    finally:
        await db.close()
