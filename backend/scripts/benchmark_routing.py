"""Phase 8 Topology A paired HTTP and 10,000-prompt CPU benchmarks.

Run in one Linux container on native storage with separate Postgres/Redis services.
Both revisions use default timeouts, a mock provider, 200 requests at C20, and
five alternating pairs per case. No test workloads may run concurrently.
"""

import argparse
import asyncio
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def percentiles(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    return {
        "mean": statistics.mean(values),
        **{
            name: ordered[min(len(ordered) - 1, int(len(ordered) * q))]
            for name, q in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99))
        },
    }


async def main(args: argparse.Namespace) -> None:
    import httpx
    from pydantic import SecretStr
    from sqlalchemy import text

    from app.core.auth import AuthContext
    from app.core.config import Settings
    from app.db.models import Base, Tenant
    from app.db.session import Database
    from app.eval.build_routing_corpus import build
    from app.registry.models import ModelRegistry
    from app.routing.features import CONFIG, TIERS, feature_signature
    from app.routing.ml import LinearModel, MLArtifact
    from app.routing.router import Router
    from app.schemas.admin import KeyCreate, TenantCreate
    from app.schemas.chat import ChatRequest
    from app.services.admin import AdminService
    from scripts import benchmark_phase51 as workers
    from scripts.benchmark_phase7b import paired, serve

    del serve  # Worker subprocess uses the existing diagnostic server implementation.
    workers.SCRIPT = Path(__file__).parent / "benchmark_phase7b.py"
    report: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "topology": "A",
        "platform": platform.platform(),
        "baseline_revision": "2f0d380",
        "current_revision": args.revision,
        "trials": [],
        "notes": [
            "Native Linux container storage; generator and one API worker in same container",
            "Mock provider, cache off, default timeouts, no simultaneous tests",
            "Baseline explicit bench serves as comparison for current auto routed to bench",
            "ML CPU timings use an untrained conservative bootstrap artifact; "
            "no real quality evidence",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def save() -> None:
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")

    with tempfile.TemporaryDirectory() as folder:
        directory = Path(folder)
        models = directory / "models.yaml"
        models.write_text(
            json.dumps(
                {
                    "models": [
                        {
                            "name": "bench",
                            "provider": "mock",
                            "upstream_model": "echo",
                            "tier": "small",
                            "context_window": 32000,
                            "enabled": True,
                            "input_price_per_1m": "1",
                            "output_price_per_1m": "2",
                        }
                    ]
                }
            )
        )
        config = Settings(
            models_path=models,
            database_url=SecretStr(os.environ["TEST_DATABASE_URL"]),
            db_schema="bench8_" + uuid4().hex,
            redis_prefix="bench8_" + uuid4().hex,
            cache_redis_prefix="bench8_" + uuid4().hex,
            cache_embedder="fake",
            log_level="CRITICAL",
            admin_token=SecretStr("benchmark-admin-" + "a" * 32),
            key_hash_secret=SecretStr("benchmark-hash-" + "b" * 32),
            default_rpm=1000000,
            default_tpm=1000000,
        )
        database = Database(config)
        settings_path = directory / "settings.json"
        values = config.model_dump(mode="json", exclude_none=True)
        for name in (
            "database_url",
            "redis_url",
            "cache_redis_url",
            "admin_token",
            "key_hash_secret",
        ):
            values[name] = getattr(config, name).get_secret_value()
        settings_path.write_text(json.dumps(values))
        try:
            async with database.engine.begin() as connection:
                await connection.execute(text(f'CREATE SCHEMA "{config.db_schema}"'))
                await connection.run_sync(Base.metadata.create_all)
            service = AdminService(database.sessions, config, ModelRegistry.load(models))
            tenant = await service.create_tenant(TenantCreate(name="Benchmark", slug="benchmark"))
            key = await service.create_key(tenant.id, KeyCreate(name="bench"))

            async def load(client: httpx.AsyncClient, model: str, count: int) -> dict[str, Any]:
                gate = asyncio.Semaphore(20)
                samples: list[dict[str, Any]] = []

                async def request(i: int) -> None:
                    async with gate:
                        started = time.perf_counter()
                        response = await client.post(
                            "/v1/chat/completions",
                            headers={"Authorization": "Bearer " + key.key},
                            json={
                                "model": model,
                                "messages": [{"role": "user", "content": f"Hello {i}"}],
                                "temperature": 0,
                                "max_tokens": 100,
                            },
                        )
                        samples.append(
                            {
                                "latency_ms": (time.perf_counter() - started) * 1000,
                                "status": response.status_code,
                                "id": response.headers.get("X-Gateway-Request-ID"),
                                "routed_model": response.headers.get("X-Gateway-Route-Model"),
                            }
                        )

                started = time.perf_counter()
                await asyncio.gather(*(request(i) for i in range(count)))
                elapsed = time.perf_counter() - started
                return {
                    "samples": samples,
                    "elapsed_seconds": elapsed,
                    "throughput": count / elapsed,
                    **{
                        k + "_ms": v
                        for k, v in percentiles([s["latency_ms"] for s in samples]).items()
                    },
                }

            for case in ("explicit_off", "auto_on"):
                for pair in range(5):
                    order = ("baseline", "current") if pair % 2 == 0 else ("current", "baseline")
                    for phase in order:
                        async with database.sessions.begin() as session:
                            row = await session.get(Tenant, tenant.id)
                            assert row is not None
                            row.routing_mode = (
                                "on" if case == "auto_on" and phase == "current" else "off"
                            )
                        source = args.baseline if phase == "baseline" else ROOT
                        model = "auto" if case == "auto_on" and phase == "current" else "bench"
                        async with workers.servers(source, settings_path) as clients:
                            client = clients[0]
                            await load(client, model, 20)
                            await client.post("/_benchmark/drain")
                            trial = await load(client, model, 200)
                            diagnostics = (await client.post("/_benchmark/drain")).json()
                        identities = {s["id"] for s in trial["samples"]}
                        rows = [
                            r
                            for r in diagnostics["metrics"]["recent_requests"]
                            if r["request_id"] in identities
                        ]
                        trial.update(
                            case=case,
                            pair=pair,
                            phase=phase,
                            redis_calls_per_request=statistics.mean(
                                r["command_count"] for r in rows
                            )
                            if rows
                            else None,
                            attributed_requests=len(rows),
                            valid=len(rows) == 200
                            and all(s["status"] == 200 for s in trial["samples"]),
                            diagnostics=diagnostics,
                        )
                        report["trials"].append(trial)
                        save()
                report.setdefault("paired", {})[case] = paired(
                    [t for t in report["trials"] if t["case"] == case]
                )
            corpus = build()
            registry = ModelRegistry.model_validate(
                {
                    "models": [
                        {
                            "name": t,
                            "provider": "mock",
                            "upstream_model": t,
                            "tier": t,
                            "context_window": 32000,
                            "enabled": True,
                            "input_price_per_1m": "1",
                            "output_price_per_1m": "2",
                            "supports_tools": True,
                            "supports_json_mode": True,
                        }
                        for t in TIERS
                    ]
                }
            )
            router = Router(registry)
            router.artifact = MLArtifact(
                router_version="bootstrap-v2",
                feature_version=CONFIG.feature_version,
                feature_signature=feature_signature(),
                hashing_dimension=CONFIG.hashing_dimension,
                tiers=list(TIERS),
                models={
                    t: LinearModel(weights={}, intercept=36 if t == "powerful" else -36)
                    for t in TIERS
                },
                thresholds=dict(CONFIG.ml_thresholds),
                dataset_hash="untrained",
                trained_at="2026-12-11",
                provenance="conservative untrained bootstrap; real training pending",
            )
            context = AuthContext(UUID(int=0), "bench", UUID(int=0), None)
            prompts = [
                ChatRequest(model="auto", messages=r.messages, max_tokens=256) for r in corpus
            ]
            for engine in ("rules", "ml"):
                samples = []
                ctx = replace(context, routing_engine=engine)
                for i in range(10000):
                    began = time.perf_counter_ns()
                    router.decide(prompts[i % len(prompts)], ctx)
                    samples.append((time.perf_counter_ns() - began) / 1000)
                report.setdefault("router_us", {})[engine] = {
                    **percentiles(samples),
                    "n": len(samples),
                    "raw": samples,
                }
            distribution: Counter[str] = Counter()
            for record, prompt in zip(corpus, prompts, strict=True):
                tier = router.decide(prompt, context).routed_tier
                distribution[f"{record.category}:{record.difficulty}:{tier}"] += 1
            report["distribution"] = dict(distribution)
            report["finished_at"] = datetime.now(UTC).isoformat()
            save()
        finally:
            async with database.engine.begin() as connection:
                await connection.execute(
                    text(f'DROP SCHEMA IF EXISTS "{config.db_schema}" CASCADE')
                )
            await database.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    asyncio.run(main(parser.parse_args()))
