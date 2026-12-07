"""Paired Phase 3/4 HTTP measurements plus deployment distribution and recovery.

Run with --phase3-source pointing at the backend directory in a clean Phase 3 checkout.
Both revisions use this exact worker, interpreter, database, payload and HTTP configuration.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]


class MeasurementLoop(asyncio.SelectorEventLoop):
    """Match timer resolution to perf_counter, including on Windows.

    The default Windows monotonic clock can advertise a 15.6 ms resolution;
    asyncio may then wake a 12.5 ms pacing timer immediately under active I/O.
    Both revisions use this identical loop for every measured worker.
    """

    def __init__(self) -> None:
        super().__init__()
        self._clock_resolution = time.get_clock_info("perf_counter").resolution

    def time(self) -> float:
        return time.perf_counter()


def summary(samples: list[float], elapsed: float) -> dict[str, float]:
    ordered = sorted(samples)
    return {
        "mean_ms": statistics.mean(samples),
        "p50_ms": statistics.median(samples),
        "p95_ms": ordered[int(0.95 * (len(ordered) - 1))],
        "throughput_rps": len(samples) / elapsed,
    }


async def worker(args: argparse.Namespace) -> dict[str, Any]:
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(args.source))
    import logging

    from pydantic import SecretStr
    from sqlalchemy import func, select, text

    from app.core.config import Settings
    from app.db.models import Base, RequestLog
    from app.db.session import Database
    from app.main import create_app
    from app.registry.models import ModelRegistry
    from app.services.admin import AdminService
    from scripts.benchmark import network_client

    model: dict[str, Any] = {
        "name": "bench",
        "provider": "mock",
        "upstream_model": "echo",
        "input_price_per_1m": 0,
        "output_price_per_1m": 0,
        "tier": "small",
        "context_window": 8192,
        "enabled": True,
    }
    if args.scenario != "happy":
        model["balancing"] = args.strategy
        model["deployments"] = [
            {"id": f"d{i}", "provider": "mock", "upstream_model": "echo", "weight": w}
            for i, w in enumerate([3, 2, 1] if args.scenario == "distribution" else [1, 1])
        ]
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "models.yaml"
        path.write_text(json.dumps({"models": [model]}), encoding="utf-8")
        settings = Settings(
            models_path=path,
            log_level="CRITICAL",
            admin_token=SecretStr("benchmark-admin-" + "a" * 32),
            key_hash_secret=SecretStr("benchmark-hash-" + "b" * 32),
            database_url=SecretStr(
                os.getenv(
                    "TEST_DATABASE_URL",
                    "postgresql+asyncpg://gateway:gateway-dev-password@127.0.0.1:55432/gateway_test",
                )
            ),
            db_schema="bench4_" + uuid4().hex,
            mock_latency_ms=0,
            retry_base_delay_ms=0,
            retry_max_delay_ms=0,
            openai_api_key=None,
            groq_api_key=None,
            gemini_api_key=None,
        )
        if args.scenario == "incident":
            settings.health.enabled = not args.breaker_disabled
            settings.health.consecutive_failures = 2
            settings.health.cooldown_seconds = 0.25
            settings.health.max_cooldown_seconds = 0.5
            settings.health.healthy_reset_seconds = 1
        database = Database(settings)
        try:
            async with database.engine.begin() as connection:
                await connection.execute(text(f'CREATE SCHEMA "{settings.db_schema}"'))
                await connection.run_sync(Base.metadata.create_all)
            key = await AdminService(database.sessions, settings, ModelRegistry.load(path)).seed()
            app = create_app(settings)
            async with app.router.lifespan_context(app):
                logging.getLogger("gateway").setLevel(logging.CRITICAL)
                async with network_client(app) as client:
                    headers = {"Authorization": "Bearer " + key.key}
                    payload = {
                        "model": "bench",
                        "messages": [{"role": "user", "content": "benchmark"}],
                    }
                    warm = await client.post("/v1/chat/completions", json=payload, headers=headers)
                    assert warm.status_code == 200
                    semaphore = asyncio.Semaphore(20)
                    records: list[dict[str, Any]] = []
                    start = time.perf_counter()

                    async def call(index: int) -> None:
                        async with semaphore:
                            before = time.perf_counter()
                            response = await client.post(
                                "/v1/chat/completions", json=payload, headers=headers
                            )
                            records.append(
                                {
                                    "index": index,
                                    "start_s": before - start,
                                    "end_s": time.perf_counter() - start,
                                    "latency_ms": (time.perf_counter() - before) * 1000,
                                    "status": response.status_code,
                                    "deployment": response.headers.get("x-gateway-deployment"),
                                    "attempts": int(
                                        response.headers.get("x-gateway-attempts", "0")
                                    ),
                                }
                            )

                    incident: dict[str, Any] = {}
                    transition_events: list[dict[str, Any]] = []
                    if args.scenario != "happy":
                        import random

                        from app.services.balancing import BalancedSelector

                        app.state.gateway.selector = BalancedSelector(
                            app.state.gateway.models,
                            app.state.gateway.health,
                            app.state.gateway.available,
                            rng=random.Random(42),
                            breaker_enabled=settings.health.enabled,
                        )
                    if args.scenario == "incident":

                        class Capture(logging.Handler):
                            def emit(self, record: logging.LogRecord) -> None:
                                if record.getMessage() == "circuit_transition":
                                    transition_events.append(
                                        {
                                            "at_s": time.perf_counter() - start,
                                            "to_state": record.__dict__["to_state"],
                                            "reason": record.__dict__["reason"],
                                        }
                                    )

                        logging.getLogger("gateway").handlers = [Capture()]
                        logging.getLogger("gateway").setLevel(logging.INFO)
                    if args.scenario == "incident":
                        from app.providers.base import ProviderRequest
                        from app.providers.errors import ProviderUnavailable
                        from app.providers.mock import MockProvider
                        from app.schemas.chat import NormalizedResponse

                        events: list[dict[str, float | str]] = []

                        class IncidentMock(MockProvider):
                            async def complete(
                                self, request: ProviderRequest
                            ) -> NormalizedResponse:
                                elapsed = time.perf_counter() - start
                                if 1 <= elapsed < 3:
                                    events.append({"event": "failure", "at_s": elapsed})
                                    await asyncio.sleep(0.04)
                                    raise ProviderUnavailable()
                                response = await super().complete(request)
                                events.append(
                                    {"event": "success", "at_s": time.perf_counter() - start}
                                )
                                return response

                        app.state.gateway.providers["deployment:d0"] = IncidentMock(5)
                        app.state.gateway.providers["deployment:d1"] = MockProvider(5)

                        async def steady() -> None:
                            pending = []
                            for i in range(400):
                                pending.append(asyncio.create_task(call(i)))
                                await asyncio.sleep(0.0125)
                            await asyncio.gather(*pending)

                        setup_elapsed = time.perf_counter() - start
                        start = time.perf_counter()
                        await steady()
                        before_incident = [r["latency_ms"] for r in records if r["start_s"] < 1]
                        during = [r for r in records if 1 <= r["start_s"] < 3]
                        if not before_incident or not during:
                            raise RuntimeError(
                                f"Missing incident phase samples: setup={setup_elapsed}, "
                                f"starts={[r['start_s'] for r in records]}"
                            )
                        opens = []
                        # Transition timestamps use the monotonic clock.
                        state = await app.state.gateway.health.snapshot("d0")
                        incident = {
                            "failure_start_s": 1,
                            "recovery_s": 3,
                            "events": events,
                            "transitions": transition_events,
                            "final_health": state,
                            "client_error_rate": sum(r["status"] != 200 for r in during)
                            / len(during),
                            "extra_p95_ms": summary([r["latency_ms"] for r in during], 2)["p95_ms"]
                            - summary(before_incident, 1)["p95_ms"],
                            "recovery_to_traffic_s": min(
                                float(e["at_s"]) - 3
                                for e in events
                                if e["event"] == "success" and float(e["at_s"]) >= 3
                            ),
                            "breaker_disabled": args.breaker_disabled,
                        }
                        # Transition events are captured by a handler below in all incident runs.
                        opens = [t for t in transition_events if t["to_state"] == "OPEN"]
                        failures = [float(e["at_s"]) for e in events if e["event"] == "failure"]
                        incident["first_failure_to_open_s"] = (
                            opens[0]["at_s"] - min(failures) if opens and failures else None
                        )
                    else:
                        start = time.perf_counter()
                        await asyncio.gather(
                            *(call(i) for i in range(200 if args.scenario == "happy" else 2000))
                        )
                    elapsed = time.perf_counter() - start
                    await app.state.usage_logger.flush()
                    async with app.state.database.sessions() as session:
                        saved = await session.scalar(select(func.count()).select_from(RequestLog))
                    counts: dict[str, int] = {}
                    for r in records:
                        d = str(r["deployment"])
                        counts[d] = counts.get(d, 0) + 1
                    return {
                        "source": str(args.source),
                        "scenario": args.scenario,
                        "summary": summary([r["latency_ms"] for r in records], elapsed),
                        "records": records,
                        "deployment_counts": counts,
                        "persisted": saved,
                        "dropped": app.state.usage_logger.dropped_records,
                        "failed": app.state.usage_logger.failed_records,
                        "incident": incident,
                    }
        finally:
            async with database.engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{settings.db_schema}" CASCADE'))
            await database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase3-source", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "benchmark-phase4.json")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--source", default=str(ROOT))
    parser.add_argument(
        "--scenario", choices=["happy", "distribution", "incident"], default="happy"
    )
    parser.add_argument("--strategy", default="weighted_round_robin")
    parser.add_argument("--breaker-disabled", action="store_true")
    args = parser.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    if args.worker:
        with asyncio.Runner(loop_factory=MeasurementLoop) as runner:
            print(json.dumps(runner.run(worker(args))))
        return
    if args.phase3_source is None:
        parser.error("--phase3-source is required")
    result: dict[str, Any] = {
        "platform": platform.platform(),
        "event_loop": "SelectorEventLoop using perf_counter time and timer resolution",
        "python": sys.version,
        "command": sys.argv,
        "paired_trials": [],
        "distribution": {},
        "incidents": [],
    }

    def run(source: Path, scenario: str, *extra: str) -> dict[str, Any]:
        command = [
            sys.executable,
            str(Path(__file__).resolve()),
            "--worker",
            "--source",
            str(source.resolve()),
            "--scenario",
            scenario,
            *extra,
        ]
        completed = subprocess.run(command, capture_output=True, text=True)
        if completed.returncode:
            failure = {
                "command": command,
                "returncode": completed.returncode,
                "stderr": completed.stderr,
                "stdout": completed.stdout,
            }
            args.output.with_suffix(".failure.json").write_text(
                json.dumps(failure, indent=2), encoding="utf-8"
            )
            raise RuntimeError(f"Benchmark worker failed: {completed.stderr}")
        data: dict[str, Any] = json.loads(completed.stdout)
        return data

    for pair in range(5):
        data = {}
        for phase in ["phase3", "phase4"] if pair % 2 == 0 else ["phase4", "phase3"]:
            data[phase] = run(args.phase3_source if phase == "phase3" else ROOT, "happy")
        result["paired_trials"].append(data)
        args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"paired trial {pair + 1}/5 complete", flush=True)
    differences = [
        p["phase4"]["summary"]["mean_ms"] - p["phase3"]["summary"]["mean_ms"]
        for p in result["paired_trials"]
    ]
    difference = statistics.mean(differences)
    half = 2.776 * statistics.stdev(differences) / 5**0.5
    result["paired_difference_mean_ms"] = difference
    result["paired_difference_95_t_interval_ms"] = [difference - half, difference + half]
    for strategy in ["weighted_round_robin", "weighted_random", "least_inflight", "latency_ewma"]:
        result["distribution"][strategy] = run(ROOT, "distribution", "--strategy", strategy)
        args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"distribution {strategy} complete", flush=True)
    for pair in range(5):
        for disabled in [False, True] if pair % 2 == 0 else [True, False]:
            trial = run(ROOT, "incident", *(["--breaker-disabled"] if disabled else []))
            trial["pair"] = pair + 1
            result["incidents"].append(trial)
        args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(f"incident pair {pair + 1}/5 complete", flush=True)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(str(args.output))


if __name__ == "__main__":
    main()
