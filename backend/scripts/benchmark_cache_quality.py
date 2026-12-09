"""Offline CPU embedding, ANN scaling and uncalibrated near-miss smoke qualification."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import statistics
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import SecretStr
from sqlalchemy import select, text

from app.core.config import Settings
from app.db.models import Base, CacheEntry, Tenant
from app.db.session import Database
from app.repositories.cache import CacheRepository
from app.services.embeddings import SentenceTransformerEmbedder, normalized


def percentiles(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    return {
        "p50_ms": ordered[len(ordered) // 2],
        "p95_ms": ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))],
        "mean_ms": statistics.mean(values),
    }


PARAPHRASES = [
    ("How do I reset my password?", "How can I change a forgotten password?"),
    ("Where can I find my invoice?", "Where is my billing invoice located?"),
    ("How do I cancel my subscription?", "What steps cancel a subscription?"),
    ("What is the capital of France?", "Name the French capital."),
    ("How can I learn Python?", "How should a beginner study Python programming?"),
    ("How do I cook rice?", "What is the method for cooking rice?"),
    ("What causes rain?", "Why does rainfall happen?"),
    ("How do I back up my files?", "How can I create a backup of my files?"),
    ("What time does the store open?", "When is the shop open for business?"),
    ("How can I improve sleep?", "What helps improve sleep quality?"),
    ("Explain photosynthesis.", "Describe how photosynthesis works."),
    ("How do I restart my computer?", "What steps reboot a computer?"),
    ("Where is the nearest train station?", "Where can I find a nearby railway station?"),
    ("How do I create an account?", "What is the process to register an account?"),
    ("What does HTTP mean?", "What is the meaning of HTTP?"),
    ("How can I save electricity?", "What reduces electricity consumption?"),
    ("How do I update my email address?", "How can I change the email on my account?"),
    ("What is machine learning?", "Explain the concept of machine learning."),
    ("How do I export a PDF?", "How can I save this document as a PDF?"),
    ("How do I report a software bug?", "What is the procedure for filing a bug report?"),
]
NEAR_MISSES = [
    ("Is this safe for adults?", "Is this safe for children?"),
    ("Give Alice 10 dollars.", "Give Alice 100 dollars."),
    ("The payment was approved.", "The payment was not approved."),
    ("Alice paid Bob.", "Bob paid Alice."),
    ("Delete the draft.", "Do not delete the draft."),
    ("Take 5 milligrams.", "Take 50 milligrams."),
    ("Can cats eat chocolate?", "Can dogs eat chocolate?"),
    ("Return the largest number.", "Return the smallest number."),
    ("The meeting is on Monday.", "The meeting is on Tuesday."),
    ("Set the temperature to 20 degrees.", "Set the temperature to 30 degrees."),
    ("Allow access to tenant A.", "Allow access to tenant B."),
    ("Translate English to Spanish.", "Translate Spanish to English."),
    ("Is the drug safe during pregnancy?", "Is the drug unsafe during pregnancy?"),
    ("The server must accept connections.", "The server must reject connections."),
    ("Buy 100 shares of stock A.", "Sell 100 shares of stock A."),
    ("The budget is 1000 dollars.", "The budget is 10000 dollars."),
    ("Is this policy valid in India?", "Is this policy valid in Canada?"),
    ("Copy the file from A to B.", "Copy the file from B to A."),
    ("The user is authorized.", "The user is unauthorized."),
    ("Use version 1.2.", "Use version 2.1."),
]


async def embeddings(config: Settings) -> dict[str, Any]:
    result: dict[str, Any] = {"workers": [], "model": config.cache_embedding_model}
    for workers in dict.fromkeys((1, 4, min(8, os.cpu_count() or 1))):
        embedder = SentenceTransformerEmbedder(
            config.model_copy(
                update={"cache_embedding_workers": workers, "cache_embedding_lru_size": 0}
            )
        )
        await embedder.start()
        lag: list[float] = []

        async def monitor(samples: list[float] = lag) -> None:
            while True:
                before = time.perf_counter()
                await asyncio.sleep(0.005)
                samples.append(max(0.0, (time.perf_counter() - before - 0.005) * 1000))

        task = asyncio.create_task(monitor())
        before, cpu = time.perf_counter(), time.process_time()
        gate = asyncio.Semaphore(20)

        async def one(
            index: int,
            semaphore: asyncio.Semaphore = gate,
            worker: SentenceTransformerEmbedder = embedder,
        ) -> None:
            async with semaphore:
                await worker.embed(f"How can I reset password for account number {index}?")

        await asyncio.gather(*(one(i) for i in range(200)))
        elapsed, cpu_used = time.perf_counter() - before, time.process_time() - cpu
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        result["workers"].append(
            {
                "workers": workers,
                "requests": 200,
                "concurrency": 20,
                "throughput": 200 / elapsed,
                "elapsed_seconds": elapsed,
                "cpu_seconds": cpu_used,
                "cpu_percent_one_core": 100 * cpu_used / elapsed,
                "latency": percentiles(list(embedder.scheduler.latencies)),
                "loop_lag": percentiles(lag),
                "samples_ms": list(embedder.scheduler.latencies),
                "loop_lag_ms": lag,
            }
        )
        if workers == 1:
            result["smoke"] = []
            for label, pairs in (("paraphrase", PARAPHRASES), ("near_miss", NEAR_MISSES)):
                for a, b in pairs:
                    av, bv = await embedder.embed(a), await embedder.embed(b)
                    score = sum(x * y for x, y in zip(av, bv, strict=True))
                    result["smoke"].append(
                        {"kind": label, "a": a, "b": b, "similarity": score, "hit": score >= 0.95}
                    )
        await embedder.close()
    return result


async def scaling(config: Settings, checkpoint: Path | None = None) -> list[dict[str, Any]]:
    database = Database(config)
    result = []
    tenants = [uuid4() for _ in range(10)]
    try:
        async with database.engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{config.db_schema}"'))
            await connection.run_sync(Base.metadata.create_all)
        async with database.sessions.begin() as session:
            session.add_all(Tenant(id=t, name="Scale", slug=str(t)) for t in tenants)
        previous = 0
        for total in (1000, 10000, 100000):
            before = time.perf_counter()
            async with database.sessions.begin() as session:
                for tenant in tenants:
                    for first in range(previous // 10 + 1, total // 10 + 1, 250):
                        await session.execute(
                            text("""
                        INSERT INTO cache_entries (id,tenant_id,scope_key,model_alias,
                            context_fingerprint,request_hash,embedding_model,embedding_dimension,
                            embedding,response,prompt_tokens,completion_tokens,original_cost,
                            original_provider,original_model,expires_at,size_bytes,source_request_id)
                        SELECT md5(CAST(:tenant AS text)||g.i)::uuid,
                            CAST(:tenant AS uuid),'','scale',
                            'ctx','scale-'||g.i,'synthetic',384,
                            ARRAY(SELECT sin(g.i*j.i*.017)+cos(g.i+j.i*.041)
                                FROM generate_series(1,384) j(i))::public.vector(384),
                            '{}'::jsonb,1,1,0,'mock','echo',now()+interval '1 day',100,
                            CAST(:tenant AS uuid) FROM generate_series(
                                CAST(:first AS integer),CAST(:last AS integer)) g(i)
                    """),
                            {
                                "tenant": str(tenant),
                                "first": first,
                                "last": min(first + 249, total // 10),
                            },
                        )
            inserted = time.perf_counter() - before
            latencies, exact_latencies, matches, errors = [], [], 0, []
            async with database.sessions.begin() as session:
                await session.execute(text("ANALYZE cache_entries"))
            # Perturbed stored vectors; exact oracle disables ANN indexes.
            for i in range(30):
                tenant = tenants[i % len(tenants)]
                async with database.sessions() as session:
                    entry = await session.scalar(
                        select(CacheEntry).where(
                            CacheEntry.tenant_id == tenant,
                            CacheEntry.request_hash == f"scale-{1 + (i * 31) % (total // 10)}",
                        )
                    )
                    assert entry is not None
                    vector = normalized(
                        [
                            x + (0.02 if (j + i) % 7 == 0 else 0)
                            for j, x in enumerate(entry.embedding)
                        ]
                    )
                async with database.sessions.begin() as session:
                    await session.execute(text("SET LOCAL enable_seqscan=off"))
                    await session.execute(text("SET LOCAL enable_bitmapscan=off"))
                    await session.execute(text("SET LOCAL enable_sort=off"))
                    started = time.perf_counter()
                    try:
                        match = await CacheRepository(session).nearest(
                            tenant, "", "scale", "ctx", "synthetic", vector, config
                        )
                        latencies.append((time.perf_counter() - started) * 1000)
                    except Exception as error:
                        match = None
                        errors.append(type(error).__name__)
                async with database.sessions.begin() as session:
                    await session.execute(text("SET LOCAL enable_indexscan=off"))
                    await session.execute(text("SET LOCAL enable_bitmapscan=off"))
                    started = time.perf_counter()
                    oracle = await session.scalar(
                        select(CacheEntry.id)
                        .where(CacheEntry.tenant_id == tenant)
                        .order_by(CacheEntry.embedding.op("OPERATOR(public.<=>)")(vector))
                        .limit(1)
                    )
                    exact_latencies.append((time.perf_counter() - started) * 1000)
                matches += bool(match and match[0].id == oracle)
            result.append(
                {
                    "entries": total,
                    "tenants": 10,
                    "queries": 30,
                    "recall": matches / 30,
                    "lookup": percentiles(latencies) if latencies else None,
                    "brute_force": percentiles(exact_latencies),
                    "lookup_ms": latencies,
                    "brute_force_ms": exact_latencies,
                    "errors": errors,
                    "insert_seconds": inserted,
                }
            )
            previous = total
            if checkpoint is not None:
                await asyncio.to_thread(checkpoint.write_text, json.dumps(result, indent=2))
            print("scaling", total, result[-1]["recall"], flush=True)
    finally:
        async with database.engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{config.db_schema}" CASCADE'))
        await database.close()
    return result


async def main() -> None:
    config = Settings(
        db_schema="quality6_" + uuid4().hex,
        cache_embedder="sentence-transformers",
        database_url=SecretStr(
            os.getenv(
                "TEST_DATABASE_URL",
                "postgresql+asyncpg://gateway:gateway-dev-password@postgres:5432/gateway_test",
            )
        ),
    )
    result: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "cpu_count": os.cpu_count(),
        "package_versions": {
            name: version(name)
            for name in ("torch", "sentence-transformers", "sqlalchemy", "asyncpg")
        },
        "lookup_timeout_ms": config.cache_lookup_timeout_ms,
        "threshold": 0.95,
    }
    output = Path(os.getenv("CACHE_QUALITY_OUTPUT", "/tmp/quality.json"))
    try:
        result["embeddings"] = await embeddings(config)
        await asyncio.to_thread(output.write_text, json.dumps(result, indent=2))
        print("embeddings complete", flush=True)
        result["scaling"] = await scaling(
            config, output.with_name(output.stem + "-scaling-progress.json")
        )
    finally:
        result["finished_at"] = datetime.now(UTC).isoformat()
        await asyncio.to_thread(output.write_text, json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
