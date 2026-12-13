"""Phase 9 paired Topology A mocks. Run alone, on native Linux container storage."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import random
import statistics
import tempfile
import time
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from scripts.benchmark_phase7b import paired
from scripts.benchmark_routing import percentiles

ROOT = Path(__file__).resolve().parents[1]
HARNESS_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def intervals(values: list[float]) -> dict[str, list[float]]:
    rng = random.Random(42)
    estimates: dict[str, list[float]] = defaultdict(list)
    for _ in range(200):
        for name, value in percentiles(rng.choices(values, k=len(values))).items():
            estimates[name].append(value)
    return {name: [sorted(samples)[5], sorted(samples)[194]] for name, samples in estimates.items()}


def cpu() -> dict[str, Any]:
    from app.quality.evaluator import EvaluationInput, Evaluator

    result = {}
    for length in (100, 1000, 20000):
        evaluator, traced = Evaluator(), Evaluator(measure_checks=True)
        samples = []
        stages: dict[str, list[float]] = defaultdict(list)
        dense = " ".join(f"word{j}" for j in range(length))
        variants: list[tuple[EvaluationInput, str, str]] = []
        for i in range(10000):
            request, answer, finish = (
                EvaluationInput((f"Hello {i}",)),
                f"Reply {i} " + dense,
                "stop",
            )
            case = i % 14
            if case == 1:
                fmt = {
                    "type": "json_schema",
                    "json_schema": {
                        "schema": {
                            "type": "object",
                            "required": ["id", "text"],
                            "properties": {"id": {"type": "integer"}, "text": {"type": "string"}},
                        }
                    },
                }
                request = EvaluationInput(("Return JSON",), response_format=fmt)
                padding = max(0, length - len(json.dumps({"id": i, "text": ""})))
                answer = json.dumps({"id": i, "text": "x" * padding})
            elif case == 2:
                request, answer = EvaluationInput((f"Calculate {i}+3",)), str(i + 3)
            elif case == 3:
                request, answer = (
                    EvaluationInput(("Write Python code",)),
                    f"```python\nanswer={i}\n```",
                )
            elif case == 4:
                request, answer = (
                    EvaluationInput(("Give a detailed explanation",)),
                    (f"loop{i} ") * (length // 4 + 1),
                )
            elif case == 5:
                request, answer = (
                    EvaluationInput(("Give exactly 3 bullet points",)),
                    f"- item{i}A\n- item{i}B\n- item{i}C",
                )
            elif case == 6:
                answer = f"As an AI language model, I cannot assist with this request {i}."
            elif case == 7:
                request, answer = (
                    EvaluationInput(("Explain the history and the topic from this information.",)),
                    f"Это подробный ответ на русском языке {i}.",
                )
            elif case == 8:
                request, answer = (
                    EvaluationInput(("Choose an option:\nA. Red\nB. Blue",)),
                    f"A. Red {i}",
                )
            elif case == 9:
                request, answer = (
                    EvaluationInput((f"Classify using labels: red{i}, blue{i}",)),
                    f"red{i}",
                )
            elif case == 10:
                request, answer = (
                    EvaluationInput(("Return JSON",)),
                    '{"id":' + str(i) + ',"broken":',
                )
            elif case == 11:
                request, answer = EvaluationInput(("At most 2 words",)), f"answer{i}"
            elif case == 12:
                request, answer, finish = (
                    EvaluationInput(("Give a useful answer.",), 32 if i % 2 else None),
                    f"truncated{i}",
                    "length",
                )
            elif case == 13:
                answer = "\t" * (i % 9) + " "
            variants.append((request, answer[:length].ljust(length), finish))
        for i in range(10000):
            request, text, finish = variants[i]
            began = time.perf_counter_ns()
            evaluator.evaluate(request, text, finish_reason=finish)
            samples.append((time.perf_counter_ns() - began) / 1000)
        for i in range(10000):
            request, text, finish = variants[i]
            traced.evaluate(request, text, finish_reason=finish)
            for name, value in traced.last_timings_us.items():
                stages[name].append(value)
        result[str(length)] = {
            "total_us": percentiles(samples),
            "total_ci95_us": intervals(samples),
            "n": len(samples),
            "raw_total_us": samples,
            "stages_us": {
                name: {**percentiles(values), "n": len(values), "raw": values}
                for name, values in stages.items()
            },
        }
    return {
        "evaluator_version": Evaluator().version,
        "archetypes": 14,
        "interval_method": (
            "Percentile bootstrap, 200 resamples, seed 42; "
            "independent mixture samples, not worst-case bounds."
        ),
        "lengths": result,
        "note": (
            "Total measured without stage instrumentation. Stage timings include "
            "timer/bookkeeping overhead and shared preparation separately; no timer "
            "overhead subtraction. Varied responses truncated to indicated characters."
        ),
    }


async def run(args: argparse.Namespace) -> None:
    import httpx
    from pydantic import SecretStr
    from sqlalchemy import select, text

    from app.core.config import Settings
    from app.db.models import Base, RequestCascadeStep, RequestLog, Tenant
    from app.db.session import Database
    from app.registry.models import ModelRegistry
    from app.schemas.admin import KeyCreate, TenantCreate
    from app.services.admin import AdminService
    from scripts import benchmark_phase51 as workers

    workers.SCRIPT = ROOT / "scripts" / "benchmark_phase7b.py"
    report: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "topology": "A",
        "platform": platform.platform(),
        "baseline_revision": "7ddb423",
        "current_revision": args.revision,
        "harness_sha256": HARNESS_SHA256,
        "trials": [],
        "notes": [
            "Mock providers only. Default request/Redis timeouts. Five alternating pairs, "
            "200 requests at concurrency 20. Run without tests/other load.",
            "Cascade off includes default deterministic monitoring on current build; "
            "monitor_only pairs compare this build against itself with monitoring off/on.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)

    def save() -> None:
        args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if args.part in ("cpu", "all"):
        report["evaluator"] = cpu()
        save()
    if args.part == "cpu":
        return
    with tempfile.TemporaryDirectory() as folder:
        directory = Path(folder)
        models = directory / "models.yaml"

        def model_data(rate: int | None = None) -> dict[str, Any]:
            values = []
            for i, tier in enumerate(("small", "medium", "powerful")):
                model: dict[str, Any] = {
                    "name": tier,
                    "provider": "mock",
                    "upstream_model": tier,
                    "tier": tier,
                    "context_window": 32000,
                    "enabled": True,
                    "input_price_per_1m": 1 if i == 0 else 4,
                    "output_price_per_1m": 1 if i == 0 else 4,
                }
                if rate is not None:
                    outputs = ["6" if i == 0 and n % 10 < rate else "5" for n in range(1000)]
                    model["deployments"] = [
                        {
                            "id": "bench-" + tier,
                            "provider": "mock",
                            "upstream_model": tier,
                            "mock": {"outputs": outputs, "latency_ms": (5, 15, 40)[i]},
                        }
                    ]
                values.append(model)
            return {"models": values}

        models.write_text(json.dumps(model_data()))
        config = Settings(
            models_path=models,
            database_url=SecretStr(os.environ["TEST_DATABASE_URL"]),
            db_schema="bench9_" + uuid4().hex,
            redis_prefix="bench9_" + uuid4().hex,
            cache_redis_prefix="bench9_" + uuid4().hex,
            cache_embedder="fake",
            log_level="CRITICAL",
            admin_token=SecretStr("benchmark-admin-" + "a" * 32),
            key_hash_secret=SecretStr("benchmark-hash-" + "b" * 32),
            default_rpm=1000000,
            default_tpm=1000000,
            mock_latency_ms=0,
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

            async def load(
                client: httpx.AsyncClient, escalation: bool = False, count: int = 200
            ) -> dict[str, Any]:
                gate = asyncio.Semaphore(20)
                samples = []

                async def one(index: int) -> None:
                    async with gate:
                        began = time.perf_counter()
                        response = await client.post(
                            "/v1/chat/completions",
                            headers={
                                "Authorization": "Bearer " + key.key,
                                "X-Gateway-Route-Tier": "small",
                            },
                            json={
                                "model": "auto",
                                "messages": [
                                    {
                                        "role": "user",
                                        "content": "Calculate 2+3"
                                        if escalation
                                        else f"Hello {index}",
                                    }
                                ],
                                "temperature": 0,
                                "max_tokens": 100,
                            },
                        )
                        samples.append(
                            {
                                "id": response.headers.get("X-Gateway-Request-ID"),
                                "index": index,
                                "status": response.status_code,
                                "latency_ms": (time.perf_counter() - began) * 1000,
                                "cascade": response.headers.get("X-Gateway-Cascade"),
                                "usage": response.json().get("usage", {}),
                            }
                        )

                began = time.perf_counter()
                await asyncio.gather(*(one(i) for i in range(count)))
                elapsed = time.perf_counter() - began
                return {
                    "samples": samples,
                    "elapsed_seconds": elapsed,
                    "throughput": count / elapsed,
                    **{
                        k + "_ms": v
                        for k, v in percentiles([s["latency_ms"] for s in samples]).items()
                    },
                }

            async def trial(source: Path, escalation: bool = False) -> dict[str, Any]:
                async with workers.servers(source, settings_path) as clients:
                    client = clients[0]
                    before = (await client.post("/_benchmark/drain")).json()
                    for attempt in range(20):
                        warm = await load(client, escalation, 20)
                        ready = (await client.post("/_benchmark/drain")).json()
                        warm_ids = {s["id"] for s in warm["samples"]}
                        requests = {
                            r["request_id"]: r
                            for r in ready["metrics"]["recent_requests"]
                            if r["request_id"] in warm_ids
                        }
                        healthy = (
                            len(requests) == 20
                            and all(
                                s["status"] == 200
                                and requests[s["id"]]["command_count"]
                                == (3 if s["cascade"] == "escalated" else 2)
                                and s["cascade"]
                                not in ("escalation_blocked", "escalation_skipped_deadline")
                                for s in warm["samples"]
                            )
                            and ready["ledger"].get("errors", 0)
                            == before["ledger"].get("errors", 0)
                        )
                        report.setdefault("warmups", []).append(
                            {
                                "source": str(source),
                                "attempt": attempt,
                                "escalation": escalation,
                                "healthy": healthy,
                                "ledger": ready["ledger"],
                                "samples": warm["samples"],
                            }
                        )
                        before = ready
                        if healthy:
                            break
                        await asyncio.sleep(1)
                    else:
                        save()
                        raise RuntimeError("Accounting did not warm up at default timeouts")
                    measured = await load(client, escalation)
                    diagnostics = (await client.post("/_benchmark/drain")).json()
                    if source == ROOT:
                        measured["quality_stats"] = (
                            await client.get(
                                "/admin/quality/stats",
                                headers={
                                    "Authorization": "Bearer "
                                    + config.admin_token.get_secret_value()
                                },
                                params={"tenant_id": str(tenant.id)},
                            )
                        ).json()
                identities = {s["id"] for s in measured["samples"]}
                rows = [
                    r
                    for r in diagnostics["metrics"]["recent_requests"]
                    if r["request_id"] in identities
                ]
                async with database.sessions() as session:
                    logged = list(
                        await session.scalars(
                            select(RequestLog).where(
                                RequestLog.id.in_(
                                    [UUID(identity) for identity in identities if identity]
                                )
                            )
                        )
                    )
                measured.update(
                    redis_calls_per_request=statistics.mean(r["command_count"] for r in rows)
                    if rows
                    else None,
                    attributed_requests=len(rows),
                    valid=len(rows) == 200
                    and len(logged) == 200
                    and diagnostics["ledger"].get("errors", 0) == before["ledger"].get("errors", 0)
                    and all(s["status"] == 200 for s in measured["samples"]),
                    quality_observations={
                        source: sum(r.quality_source == source for r in logged)
                        for source in ("cascade", "monitor")
                    },
                    warmup_attempts=attempt + 1,
                    measured_redis_errors=diagnostics["ledger"].get("errors", 0)
                    - before["ledger"].get("errors", 0),
                    diagnostics=diagnostics,
                )
                return measured

            if args.part in ("paired", "all"):
                for case in ("off", "shadow", "on", "monitor_only"):
                    for pair in range(5):
                        for phase in (
                            ("baseline", "current") if pair % 2 == 0 else ("current", "baseline")
                        ):
                            async with database.sessions.begin() as session:
                                row = await session.get(Tenant, tenant.id)
                                assert row is not None
                                row.routing_mode = "on"
                                row.cascade_mode = (
                                    case
                                    if case in ("off", "shadow", "on") and phase == "current"
                                    else "off"
                                )
                                row.quality_sampling_rate = (
                                    0 if case == "monitor_only" and phase == "baseline" else 1
                                )
                            source = (
                                ROOT
                                if phase == "current" or case == "monitor_only"
                                else args.baseline
                            )
                            measured = await trial(source)
                            measured.update(case=case, pair=pair, phase=phase)
                            report["trials"].append(measured)
                            save()
                    report.setdefault("paired", {})[case] = paired(
                        [t for t in report["trials"] if t["case"] == case]
                    )
                    save()
            if args.part in ("escalation", "all"):
                for rate in args.escalation_tenths:
                    models.write_text(json.dumps(model_data(rate)))
                    modes = {}
                    order = ("off", "on") if rate != 3 else ("on", "off")
                    for mode in order:
                        async with database.sessions.begin() as session:
                            row = await session.get(Tenant, tenant.id)
                            assert row is not None
                            row.routing_mode, row.cascade_mode = "on", mode
                        modes[mode] = await trial(ROOT, True)
                    measured = modes["on"]
                    cheaper = {
                        sample["index"]: sample["latency_ms"] for sample in modes["off"]["samples"]
                    }
                    added = [
                        s["latency_ms"] - cheaper[s["index"]]
                        for s in measured["samples"]
                        if s["cascade"] == "escalated"
                    ]
                    identities = [UUID(s["id"]) for s in measured["samples"]]
                    async with database.sessions() as session:
                        logs = list(
                            await session.scalars(
                                select(RequestLog).where(RequestLog.id.in_(identities))
                            )
                        )
                        steps = list(
                            await session.scalars(
                                select(RequestCascadeStep).where(
                                    RequestCascadeStep.request_log_id.in_(identities),
                                    RequestCascadeStep.step_number > 1,
                                )
                            )
                        )
                    waits = [
                        c["wait_ms"]
                        for r in measured["diagnostics"]["metrics"]["recent_requests"]
                        if r["request_id"] in set(map(str, identities))
                        for c in r["commands"]
                        if c["operation"] == "top_up"
                    ]
                    measured.update(
                        escalation_rate=rate / 10,
                        observed_escalation_rate=sum(r.cascade_outcome == "escalated" for r in logs)
                        / 200,
                        escalated=sum(r.cascade_outcome == "escalated" for r in logs),
                        cost=str(sum(r.cost for r in logs)),
                        always_highest_notional_cost=str(
                            sum(
                                (
                                    Decimal(s["usage"].get("total_tokens", 0)) * 4 / 1000000
                                    for s in measured["samples"]
                                ),
                                Decimal(0),
                            )
                        ),
                        cheap_only=modes["off"],
                        order=order,
                        added_wall_latency_ms=percentiles(added) if added else None,
                        added_wall_note=(
                            "Same logical request index minus same-session cheap-only trial; "
                            "includes queue/scheduling variation. Provider-only and top-up "
                            "timings are reported separately."
                        ),
                        added_provider_latency_ms=percentiles([s.latency_ms for s in steps])
                        if steps
                        else None,
                        top_up_wait_ms=percentiles(waits) if waits else None,
                        top_up_calls=len(waits),
                    )
                    report.setdefault("escalation", []).append(measured)
                    save()
        finally:
            async with database.engine.begin() as connection:
                await connection.execute(
                    text(f'DROP SCHEMA IF EXISTS "{config.db_schema}" CASCADE')
                )
            await database.close()
    report["finished_at"] = datetime.now(UTC).isoformat()
    save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--part", choices=("cpu", "paired", "escalation", "all"), default="all")
    parser.add_argument(
        "--escalation-tenths", type=int, nargs="+", choices=(1, 3, 6), default=[1, 3, 6]
    )
    asyncio.run(run(parser.parse_args()))
