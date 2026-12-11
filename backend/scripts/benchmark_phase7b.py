"""Paired Topology A cache lifecycle qualification, with raw observations and default timeouts."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]


def serve(args: argparse.Namespace) -> None:
    sys.path.insert(0, str(args.source))
    import uvicorn

    from app.core.config import Settings
    from app.main import create_app

    app = create_app(Settings(**json.loads(args.config.read_text())))

    async def drain() -> dict[str, Any]:
        for _ in range(1000):
            if all(r.completed for r in app.state.redis_metrics.recent):
                break
            await asyncio.sleep(0.01)
        await app.state.cache.flush()
        await app.state.usage_logger.flush()
        return {
            "metrics": app.state.redis_metrics.snapshot(1000),
            "cache": dict(app.state.cache.counters),
            "cache_redis": dict(app.state.cache.redis.counters),
            "ledger": dict(app.state.redis.counters),
        }

    app.add_api_route("/_benchmark/drain", drain, methods=["POST"])

    async def generation(tenant_id: UUID, model: str) -> dict[str, Any]:
        service = app.state.cache.generations
        return {"generation": service.capture(tenant_id, model).tenant, "ready": service.ready}

    app.add_api_route("/_benchmark/generation", generation, methods=["GET"])
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, log_level="warning")


def summary(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    return {
        "n": len(values),
        "mean_ms": statistics.mean(values) if values else None,
        "p50_ms": statistics.median(values) if values else None,
        "p95_ms": ordered[min(len(values) - 1, int(len(values) * 0.95))] if values else None,
        "max_ms": max(values) if values else None,
    }


def paired(trials: list[dict[str, Any]]) -> dict[str, Any]:
    differences = [
        next(t["mean_ms"] for t in trials if t["pair"] == i and t["phase"] == "current")
        - next(t["mean_ms"] for t in trials if t["pair"] == i and t["phase"] == "baseline")
        for i in range(5)
    ]
    mean = statistics.mean(differences)
    margin = 2.776445105 * statistics.stdev(differences) / 5**0.5
    return {
        "mean_difference_ms": mean,
        "interval95_ms": [mean - margin, mean + margin],
        "differences_ms": differences,
        "method": "paired Student t, five pair means, df=4",
    }


async def main(args: argparse.Namespace) -> None:
    sys.path.insert(0, str(ROOT))
    import httpx
    from pydantic import SecretStr
    from redis.asyncio import Redis
    from sqlalchemy import text

    from app.core.config import Settings
    from app.db.models import Base, Tenant
    from app.db.session import Database
    from app.eval.freshness_dataset import load as freshness_prompts
    from app.registry.models import ModelRegistry
    from app.schemas.chat import ChatRequest, NormalizedResponse
    from app.services.admin import AdminService
    from app.services.cache import CacheRecord, encode
    from app.services.cache_generations import GenerationVector
    from app.services.cache_policy import keys
    from app.services.freshness import FreshnessClassifier
    from scripts import benchmark_phase51 as workers
    from scripts.benchmark_phase6 import load

    workers.SCRIPT = SCRIPT
    report: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "topology": "A",
        "platform": platform.platform(),
        "baseline_revision": "040360b",
        "current_revision": os.getenv("P7B_REVISION", "working-tree"),
        "trials": [],
        "notes": [
            "One Linux container runs generator and one API subprocess per latency trial.",
            "Separate Postgres and Redis Compose services; no concurrent tests.",
            "Default request, lookup, Redis and DB timeouts. "
            "Cleanup interval 86400s for bulk inventory.",
            "Mock provider, fake embedder; exact mode. No semantic quality measurements.",
        ],
    }
    for name in ("cpu.max", "cpuset.cpus.effective", "memory.max"):
        path = Path("/sys/fs/cgroup") / name
        if await asyncio.to_thread(path.exists):
            report[name] = path.read_text().strip()

    def save() -> None:
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")

    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        models = folder / "models.yaml"
        models.write_text(
            json.dumps(
                {
                    "models": [
                        {
                            "name": "bench",
                            "provider": "mock",
                            "upstream_model": "echo",
                            "input_price_per_1m": "1",
                            "output_price_per_1m": "2",
                            "tier": "small",
                            "context_window": 8192,
                            "enabled": True,
                        }
                    ]
                }
            )
        )
        config = Settings(
            models_path=models,
            db_schema="bench7b_" + uuid4().hex,
            redis_prefix="bench7b_" + uuid4().hex,
            cache_redis_prefix="bench7b_" + uuid4().hex,
            cache_embedder="fake",
            log_level="CRITICAL",
            cache_cleanup_interval=86400,
            database_url=SecretStr(
                os.getenv(
                    "TEST_DATABASE_URL",
                    "postgresql+asyncpg://gateway:gateway-dev-password@127.0.0.1:55432/gateway_test",
                )
            ),
            admin_token=SecretStr("benchmark-admin-" + "a" * 32),
            key_hash_secret=SecretStr("benchmark-hash-" + "b" * 32),
            default_rpm=1000000,
            default_tpm=1000000,
        )
        database = Database(config)
        redis: Redis = Redis.from_url(config.cache_redis_url.get_secret_value())
        config_path = folder / "settings.json"

        def write_config() -> None:
            values = config.model_dump(mode="json", exclude_none=True)
            for name in (
                "database_url",
                "redis_url",
                "cache_redis_url",
                "admin_token",
                "key_hash_secret",
            ):
                values[name] = getattr(config, name).get_secret_value()
            config_path.write_text(json.dumps(values))

        async def tenant_mode(mode: str, freshness: str = "standard") -> None:
            async with database.sessions.begin() as session:
                tenant = await session.get(Tenant, key.tenant_id)
                assert tenant is not None
                tenant.cache_mode, tenant.freshness_policy = mode, freshness

        async def checked(
            client: httpx.AsyncClient, body: dict[str, Any], *, no_store: bool = False
        ) -> httpx.Response:
            headers = {"Authorization": "Bearer " + key.key}
            if no_store:
                headers["X-Gateway-Cache-Control"] = "no-store"
            response = await client.post("/v1/chat/completions", json=body, headers=headers)
            response.raise_for_status()
            return response

        def body(prompt: str) -> dict[str, Any]:
            return {
                "model": "bench",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.1,
                "max_tokens": 100,
            }

        admin = {"Authorization": "Bearer " + config.admin_token.get_secret_value()}

        async def bump(client: httpx.AsyncClient) -> httpx.Response:
            response = await client.post(
                "/admin/cache/invalidate",
                headers=admin,
                json={"tenant_id": str(key.tenant_id), "scope": "tenant", "reason": "benchmark"},
            )
            response.raise_for_status()
            return response

        async def measure(
            client: httpx.AsyncClient, kind: str, prompts: list[tuple[str, str]] | None = None
        ) -> dict[str, Any]:
            before = (await client.post("/_benchmark/drain")).json()
            result = await load(client, key.key, 200, kind, 20, prompts)
            after = (await client.post("/_benchmark/drain")).json()
            identities = {s["id"] for s in result["samples"]}
            rows = [r for r in after["metrics"]["recent_requests"] if r["request_id"] in identities]
            if len(rows) != 200:
                raise RuntimeError("Incomplete Redis command attribution")
            result.update(
                {
                    "redis_calls_per_request": statistics.mean(r["command_count"] for r in rows),
                    "cache_gets_per_request": statistics.mean(
                        sum(
                            c["operation"] == "cache" and c["command"] == "GET"
                            for c in r["commands"]
                        )
                        for r in rows
                    ),
                    "async_cache_writes_per_request": (
                        after["metrics"]["commands"].get("cache:SETEX", 0)
                        - before["metrics"]["commands"].get("cache:SETEX", 0)
                    )
                    / 200,
                    "redis_commands": rows,
                    "client_errors": sum(s["status"] != 200 for s in result["samples"]),
                    "cache_counts": {
                        name: sum(s["cache"] == name for s in result["samples"])
                        for name in ("skip", "miss", "hit-exact", "hit-semantic")
                    },
                    "cache_redis_errors": after["cache_redis"].get("errors", 0)
                    - before["cache_redis"].get("errors", 0),
                }
            )
            return result

        try:
            async with database.engine.begin() as connection:
                await connection.execute(text(f'CREATE SCHEMA "{config.db_schema}"'))
                await connection.run_sync(Base.metadata.create_all)
            key = await AdminService(database.sessions, config, ModelRegistry.load(models)).seed()
            write_config()
            if args.part in ("all", "paired"):
                for case, mode, kind in (
                    ("exact-miss", "exact", "miss"),
                    ("exact-hit", "exact", "exact"),
                    ("cache-off", "off", "miss"),
                ):
                    await tenant_mode(mode)
                    for pair in range(5):
                        for phase in (
                            ("baseline", "current") if pair % 2 == 0 else ("current", "baseline")
                        ):
                            source = args.baseline.resolve() if phase == "baseline" else ROOT
                            async with workers.servers(source, config_path) as clients:
                                for _ in range(3):
                                    await load(
                                        clients[0],
                                        key.key,
                                        1,
                                        "exact" if kind == "exact" else "miss",
                                    )
                                    await clients[0].post("/_benchmark/drain")
                                for _warmup in range(20):
                                    warm = await load(clients[0], key.key, 20, kind)
                                    await clients[0].post("/_benchmark/drain")
                                    if all(
                                        s["status"] == 200 and s["enforced"]
                                        for s in warm["samples"]
                                    ):
                                        break
                                    await asyncio.sleep(0.1)
                                else:
                                    raise RuntimeError(
                                        "Could not establish healthy rate accounting before trial"
                                    )
                                result = await measure(clients[0], kind)
                                result["warmup_attempts"] = _warmup + 1
                            report["trials"].append(
                                {"case": case, "pair": pair, "phase": phase, **result}
                            )
                            expected = (
                                "hit-exact"
                                if kind == "exact"
                                else "skip"
                                if mode == "off"
                                else "miss"
                            )
                            report["trials"][-1]["workload_valid"] = (
                                result["client_errors"] == 0
                                and result["cache_redis_errors"] == 0
                                and result["cache_counts"][expected] == 200
                                and all(s["enforced"] for s in result["samples"])
                            )
                            save()
                            print(case, pair, phase, round(result["mean_ms"], 3), flush=True)
                report["paired"] = {
                    case: paired([t for t in report["trials"] if t["case"] == case])
                    for case in ("exact-miss", "exact-hit", "cache-off")
                }
                classifier = FreshnessClassifier()
                times = []
                for row in (freshness_prompts("train") + freshness_prompts("dev")) * 10:
                    ns_start = time.perf_counter_ns()
                    classifier.classify(row["prompt"], year=2026)
                    times.append((time.perf_counter_ns() - ns_start) / 1000)
                report["classifier_us"] = {
                    "samples": times,
                    "p50": statistics.median(times),
                    "p95": sorted(times)[int(len(times) * 0.95)],
                }
                save()

            if args.part in ("all", "propagation"):
                await tenant_mode("exact")
                report["propagation"] = {}
                for scenario in ("same-instance", "pubsub", "ttl-fallback"):
                    config.cache_generation_pubsub = scenario != "ttl-fallback"
                    write_config()
                    samples = []
                    async with workers.servers(
                        ROOT, config_path, count=1 if scenario == "same-instance" else 2
                    ) as clients:
                        for trial in range(200):
                            payload = body(f"Explain binary tree item {uuid4().hex}")
                            await checked(clients[0], payload)
                            await clients[0].post("/_benchmark/drain")
                            # Establish an actual hit before invalidating on the measured instance.
                            deadline = (
                                time.monotonic() + config.cache_generation_refresh_seconds + 2
                            )
                            while (await checked(clients[-1], payload, no_store=True)).headers.get(
                                "X-Gateway-Cache"
                            ) != "hit-exact":
                                if time.monotonic() > deadline:
                                    raise RuntimeError("Could not establish pre-invalidation hit")
                                await asyncio.sleep(0.001)
                            invalidation = await bump(clients[0])
                            expected_generation = invalidation.json()["new_generation"]
                            started = time.perf_counter()
                            probes = 0
                            while True:
                                probes += 1
                                response = await checked(clients[-1], payload, no_store=True)
                                if response.headers.get("X-Gateway-Cache") == "miss":
                                    observed = (
                                        await clients[-1].get(
                                            "/_benchmark/generation",
                                            params={
                                                "tenant_id": str(key.tenant_id),
                                                "model": "bench",
                                            },
                                        )
                                    ).json()
                                    if observed["generation"] >= expected_generation:
                                        break
                                if (
                                    time.perf_counter() - started
                                    > config.cache_generation_refresh_seconds + 2
                                ):
                                    raise RuntimeError("Propagation exceeded bound")
                                await asyncio.sleep(0.002 if scenario != "ttl-fallback" else 0.02)
                            samples.append(
                                {
                                    "milliseconds": (time.perf_counter() - started) * 1000,
                                    "probes": probes,
                                    "new_generation": expected_generation,
                                    "observed_generation": observed["generation"],
                                }
                            )
                            if trial % 20 == 0:
                                print(scenario, trial, flush=True)
                    report["propagation"][scenario] = {
                        **summary([s["milliseconds"] for s in samples]),
                        "samples": samples,
                    }
                    save()
                config.cache_generation_pubsub = True
                write_config()

            if args.part in ("all", "bulk"):
                await tenant_mode("exact")
                async with workers.servers(ROOT, config_path) as clients:
                    client = clients[0]
                    await load(client, key.key, 20, "miss")
                    await client.post("/_benchmark/drain")
                    report["bulk"] = {"before": await measure(client, "miss")}
                    await load(client, key.key, 1, "exact")
                    await client.post("/_benchmark/drain")
                    report["bulk"]["before_hit"] = await measure(client, "exact")
                    empty_bumps = []
                    bulk_generation = 0
                    for _ in range(20):
                        started = time.perf_counter()
                        response = await bump(client)
                        bulk_generation = response.json()["new_generation"]
                        empty_bumps.append((time.perf_counter() - started) * 1000)
                    report["bulk"]["before_seed_generation_bump"] = {
                        **summary(empty_bumps),
                        "samples_ms": empty_bumps,
                    }
                    started = time.perf_counter()
                    bulk_response = NormalizedResponse.model_validate(
                        {
                            "id": "bulk",
                            "model": "bench",
                            "choices": [
                                {
                                    "message": {"content": "Synthetic bulk answer"},
                                    "finish_reason": "stop",
                                }
                            ],
                            "usage": {
                                "prompt_tokens": 1,
                                "completion_tokens": 1,
                                "total_tokens": 2,
                            },
                        }
                    )
                    for first in range(1, 100001, 1000):
                        records = []
                        bulk_prompts = [
                            f"Synthetic bulk prompt {i}" for i in range(first, first + 1000)
                        ]
                        for prompt in bulk_prompts:
                            bulk_payload = ChatRequest.model_validate(body(prompt))
                            request_hash, fingerprint = keys(
                                bulk_payload,
                                key.tenant_id,
                                "",
                                GenerationVector(tenant=bulk_generation),
                            )
                            now = time.time()
                            records.append(
                                CacheRecord(
                                    id=UUID(hashlib.md5(request_hash.encode()).hexdigest()),
                                    tenant_id=key.tenant_id,
                                    scope_key="",
                                    model_alias="bench",
                                    context_fingerprint=fingerprint,
                                    request_hash=request_hash,
                                    source_text=prompt,
                                    embedding_model="synthetic",
                                    response=bulk_response,
                                    original_cost=Decimal(0),
                                    original_provider="mock",
                                    original_model="echo",
                                    created=now,
                                    expires=now + 86400,
                                    source_request_id=key.tenant_id,
                                    mode="semantic",
                                    generation_tenant=bulk_generation,
                                    lexicon_version="freshness-en-v1",
                                    ttl_seconds_used=86400,
                                )
                            )
                        async with database.sessions.begin() as session:
                            await session.execute(
                                text("""
                            INSERT INTO cache_entries(id,tenant_id,scope_key,model_alias,
                              context_fingerprint,
                              request_hash,embedding_model,embedding,response,prompt_tokens,completion_tokens,
                              original_cost,original_provider,original_model,expires_at,
                              size_bytes,source_request_id,source_text,generation_tenant,
                              lexicon_version,ttl_seconds_used)
                            SELECT md5(h.request_hash)::uuid, CAST(:tenant AS uuid),'','bench',
                              :fingerprint,
                              h.request_hash,'synthetic',ARRAY[1.0]||array_fill(0.0,ARRAY[383]),
                              CAST(:response AS jsonb),1,1,0,'mock','echo',now()+interval '1 day',
                              :size,CAST(:tenant AS uuid),h.source_text,:generation,
                              'freshness-en-v1',86400
                            FROM unnest(CAST(:hashes AS text[]),CAST(:prompts AS text[]))
                              h(request_hash,source_text)
                        """),
                                {
                                    "tenant": str(key.tenant_id),
                                    "fingerprint": records[0].context_fingerprint,
                                    "hashes": [r.request_hash for r in records],
                                    "prompts": bulk_prompts,
                                    "response": bulk_response.model_dump_json(),
                                    "size": len(bulk_response.model_dump_json().encode()),
                                    "generation": bulk_generation,
                                },
                            )
                        pipeline = redis.pipeline(transaction=False)
                        for record in records:
                            pipeline.setex(
                                config.cache_redis_prefix + ":" + record.request_hash,
                                86400,
                                encode(record),
                            )
                        await pipeline.execute()
                    report["bulk"]["seed_seconds"] = time.perf_counter() - started
                    report["bulk"]["postgres_rows"] = 100000
                    report["bulk"]["redis_keys"] = 100000
                    bump_times = []
                    for _ in range(20):
                        started = time.perf_counter()
                        await bump(client)
                        bump_times.append((time.perf_counter() - started) * 1000)
                    report["bulk"]["generation_bump"] = {
                        **summary(bump_times),
                        "samples_ms": bump_times,
                    }
                    await load(client, key.key, 20, "miss")
                    await client.post("/_benchmark/drain")
                    report["bulk"]["after_bump"] = await measure(client, "miss")
                    await load(client, key.key, 1, "exact")
                    await client.post("/_benchmark/drain")
                    report["bulk"]["after_bump_hit"] = await measure(client, "exact")
                    started = time.perf_counter()
                    removed = 0
                    batches = []
                    while True:
                        response = await client.post(
                            "/admin/cache/purge",
                            headers=admin,
                            json={
                                "tenant_id": str(key.tenant_id),
                                "older_than": datetime.now(UTC).isoformat(),
                                "limit": 10000,
                            },
                        )
                        response.raise_for_status()
                        batch = response.json()
                        batches.append(batch)
                        removed += batch["entries_removed"]
                        if not batch["remaining"]:
                            break
                    report["bulk"]["physical_purge"] = {
                        "seconds": time.perf_counter() - started,
                        "rows_removed": removed,
                        "batches": batches,
                    }
                    save()

            if args.part in ("all", "mixed"):
                report["mixed"] = []
                for policy in ("off", "standard", "strict"):
                    await tenant_mode("exact", policy)
                    async with workers.servers(ROOT, config_path) as clients:
                        client = clients[0]
                        await bump(client)
                        nonce = uuid4().hex
                        stable = [
                            (nonce + f" stable {i}", f"Explain binary search variant {i}")
                            for i in range(10)
                        ]
                        volatile = [
                            (nonce + f" volatile {i}", f"What is the weather today in city {i}?")
                            for i in range(5)
                        ]
                        semi = [
                            (nonce + f" semi {i}", f"Describe the latest release of library {i}")
                            for i in range(5)
                        ]
                        for seed in stable + volatile + semi:
                            await load(client, key.key, 1, "seed", 1, [seed])
                        await client.post("/_benchmark/drain")
                        prompts = (
                            stable * 10
                            + [
                                (nonce + f" unique {i}", f"Explain graph traversal item {i}")
                                for i in range(50)
                            ]
                            + volatile * 5
                            + semi * 5
                        )
                        # Keep category attribution while shuffling deterministically.
                        import random

                        random.Random(7).shuffle(prompts)
                        observations: list[dict[str, Any]] = []
                        gate = asyncio.Semaphore(20)

                        async def mixed_request(
                            index: int,
                            prompts: list[tuple[str, str]] = prompts,
                            gate: asyncio.Semaphore = gate,
                            client: httpx.AsyncClient = client,
                            observations: list[dict[str, Any]] = observations,
                        ) -> None:
                            context, prompt = prompts[index]
                            category = context.split()[-2]
                            async with gate:
                                payload = body(prompt)
                                payload["messages"].insert(
                                    0, {"role": "system", "content": context}
                                )
                                began = time.perf_counter()
                                response = await checked(client, payload)
                                observations.append(
                                    {
                                        "index": index,
                                        "category": category,
                                        "latency_ms": (time.perf_counter() - began) * 1000,
                                        "cache": response.headers.get("X-Gateway-Cache"),
                                        "status": response.status_code,
                                    }
                                )

                        started = time.perf_counter()
                        await asyncio.gather(*(mixed_request(i) for i in range(200)))
                        elapsed = time.perf_counter() - started
                        await client.post("/_benchmark/drain")
                        result = {
                            **summary([s["latency_ms"] for s in observations]),
                            "samples": observations,
                            "elapsed_seconds": elapsed,
                            "throughput_rps": 200 / elapsed,
                            "cache_counts": {
                                name: sum(s["cache"] == name for s in observations)
                                for name in ("skip", "miss", "hit-exact")
                            },
                        }
                        result["freshness_stats"] = (
                            await client.get("/admin/cache/freshness/stats", headers=admin)
                        ).json()
                        result["repeated_volatile_hits"] = sum(
                            s["cache"] == "hit-exact" and s["category"] == "volatile"
                            for s in observations
                        )
                        result["volatile_repeat_count"] = 25
                        report["mixed"].append({"policy": policy, **result})
                        save()
            report["finished_at"] = datetime.now(UTC).isoformat()
            save()
        except BaseException as error:
            report["failure"] = {"type": type(error).__name__, "message": str(error)}
            save()
            raise
        finally:
            # Remove only this generated benchmark namespace.
            names = [name async for name in redis.scan_iter(config.cache_redis_prefix + ":*")]
            for start in range(0, len(names), 1000):
                await redis.delete(*names[start : start + 1000])
            await redis.aclose()
            async with database.engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{config.db_schema}" CASCADE'))
            await database.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--source", type=Path, default=ROOT)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--port", type=int)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument(
        "--output", type=Path, required=False, default=ROOT / "benchmark-phase7b.json"
    )
    parser.add_argument(
        "--part", choices=("all", "paired", "propagation", "bulk", "mixed"), default="all"
    )
    args = parser.parse_args()
    if args.serve:
        serve(args)
    else:
        if args.part in ("all", "paired") and not args.baseline:
            parser.error("Paired measurements require --baseline Phase 7A backend")
        sys.path.insert(0, str(ROOT))
        from scripts.benchmark_phase51 import measurement_loop

        with asyncio.Runner(loop_factory=measurement_loop) as runner:
            runner.run(main(args))
