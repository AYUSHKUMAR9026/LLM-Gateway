"""Run provisional mock-only TCP performance trials against isolated Topology A services."""

import argparse
import asyncio
import gzip
import hashlib
import json
import logging
import os
import secrets
import socket
import time
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal
from itertools import groupby
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID, uuid4

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import select, text, update

from app.core.config import Settings
from app.db.models import RequestLog, Tenant
from app.db.session import Database
from app.main import create_app
from app.providers.compatible import sse_data
from app.schemas.chat import ChatRequest, Message
from scripts.performance import (
    CLOCK_DRIFT_LIMIT,
    PRIMARY_PAIRS,
    PROFILES,
    REPORTS,
    SEED,
    WorkItem,
    evidence,
    invalid_reasons,
    json_bytes,
    paired_change,
    paired_order,
    percentiles,
    read_values,
    reduction,
    trace,
    write_json,
)

CONTAINER = os.environ.get("PERFORMANCE_TOPOLOGY") == "B"
DATABASE = (
    "postgresql+asyncpg://gateway:gateway-dev-password@postgres:5432/gateway_perf"
    if CONTAINER
    else "postgresql+asyncpg://gateway:gateway-dev-password@127.0.0.1:18532/gateway_perf"
)
ADMISSION_REDIS = "redis://redis:6379/0" if CONTAINER else "redis://127.0.0.1:18579/0"
CACHE_REDIS = "redis://redis-cache:6379/0" if CONTAINER else "redis://127.0.0.1:18580/0"
PATH = "/v1/chat/completions"
ANSWER = "Benchmark response."
STRUCTURED_ANSWER = '{"result":"Benchmark response."}'
PRICES = {"small": (1, 2), "medium": (2, 4), "powerful": (4, 8)}
USAGE = {"prompt_tokens": 16, "completion_tokens": 4, "total_tokens": 20}


@dataclass(frozen=True)
class Mode:
    cache: str = "off"
    routing: str = "off"
    engine: str = "rules"
    cascade: str = "off"
    reject_percent: int = 0
    direct: bool = False
    preload: bool = False


MODES = {
    "direct": Mode(direct=True),
    "basic": Mode(),
    "exact": Mode(cache="exact"),
    "semantic-experimental": Mode(cache="semantic"),
    "rules": Mode(routing="on"),
    "routing-shadow": Mode(routing="shadow"),
    "ml": Mode(routing="on", engine="ml"),
    "cascade": Mode(routing="on", cascade="on", reject_percent=30),
    "supported": Mode(cache="exact", routing="on", cascade="on", reject_percent=30),
}


class Server(uvicorn.Server):
    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


@asynccontextmanager
async def serve(app: FastAPI) -> AsyncIterator[str]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = Server(
            uvicorn.Config(app, access_log=False, log_config=None, timeout_graceful_shutdown=10)
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(30):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Benchmark server did not start")
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            await task


@dataclass
class Upstream:
    delay_ms: int
    reject_percent: int = 0
    tiered: bool = False
    calls: int = 0
    rejection_tiers: tuple[str, ...] = ("small", "medium")

    def app(self) -> FastAPI:
        app = FastAPI()

        @app.post(PATH)
        async def completion(request: Request) -> Response:
            payload = await request.json()
            tier = payload["model"]
            self.calls += 1
            delay = self.delay_ms
            if self.tiered:
                delay += {"small": -20, "medium": -10, "powerful": 0}[tier]
            await asyncio.sleep(max(0, delay) / 1000)
            prompt = payload["messages"][-1]["content"]
            rejected = (
                tier in self.rejection_tiers
                and int.from_bytes(hashlib.sha256(prompt.encode()).digest()[:4]) % 100
                < self.reject_percent
            )
            answer = (
                "I cannot answer."
                if rejected
                else (STRUCTURED_ANSWER if payload.get("response_format") else ANSWER)
            )
            base = {"id": "chatcmpl-local-perf", "created": 1, "model": tier}
            if not payload.get("stream"):
                return Response(
                    json.dumps(
                        {
                            **base,
                            "object": "chat.completion",
                            "usage": USAGE,
                            "choices": [
                                {
                                    "index": 0,
                                    "message": {"role": "assistant", "content": answer},
                                    "finish_reason": "length" if rejected else "stop",
                                }
                            ],
                        }
                    ),
                    media_type="application/json",
                )

            async def stream() -> AsyncIterator[str]:
                start = {"role": "assistant", "content": answer[:10]}
                end = {"content": answer[10:]}
                for delta, reason in ((start, None), (end, "stop")):
                    yield (
                        "data: "
                        + json.dumps(
                            {
                                **base,
                                "object": "chat.completion.chunk",
                                "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
                            }
                        )
                        + "\n\n"
                    )
                    if reason is None:
                        await asyncio.sleep(0.005)
                yield (
                    "data: "
                    + json.dumps(
                        {
                            **base,
                            "object": "chat.completion.chunk",
                            "choices": [],
                            "usage": USAGE,
                        }
                    )
                    + "\n\n"
                )
                yield "data: [DONE]\n\n"

            return StreamingResponse(stream(), media_type="text/event-stream")

        return app


def payload(item: WorkItem, model: str) -> dict[str, Any]:
    request = ChatRequest(
        model=model,
        messages=[Message(role="user", content=item["prompt"])],
        max_tokens=32,
        temperature=item["temperature"],
        stream=item["streaming"],
        response_format={"type": "json_object"} if item["structured"] else None,
    ).model_dump(exclude_none=True)
    if item["streaming"]:
        request["stream_options"] = {"include_usage": True}
    return request


async def sample(
    client: httpx.AsyncClient,
    item: WorkItem,
    model: str,
    headers: dict[str, str],
) -> dict[str, Any]:
    began = time.perf_counter()
    first = None
    gaps = []
    last = None
    content = ""
    status = None
    error = None
    done = False
    timing = None
    expected = STRUCTURED_ANSWER if item["structured"] else ANSWER
    try:
        async with client.stream(
            "POST", PATH, json=payload(item, model), headers=headers
        ) as response:
            status = response.status_code
            timing = response.headers.get("server-timing")
            if status != 200:
                try:
                    error = json.loads(await response.aread())["error"]["code"]
                except (ValueError, KeyError, TypeError):
                    error = "invalid_error_body"
            elif item["streaming"]:
                async for frame in sse_data(response):
                    if frame == "[DONE]":
                        done = True
                        continue
                    choices = json.loads(frame).get("choices", [])
                    part = choices[0]["delta"].get("content") if choices else None
                    if part:
                        now = time.perf_counter()
                        if last is None:
                            first = (now - began) * 1000
                        else:
                            gaps.append((now - last) * 1000)
                        last = now
                        content += part
            else:
                result = json.loads(await response.aread())
                content = result["choices"][0]["message"]["content"]
                done = result["usage"]["total_tokens"] == USAGE["total_tokens"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        error = type(exc).__name__
    valid = status == 200 and done and content in (expected, "I cannot answer.")
    return {
        "index": item["index"],
        "status": status,
        "elapsed_ms": (time.perf_counter() - began) * 1000,
        "ttft_ms": first,
        "inter_chunk_ms": gaps,
        "streaming": item["streaming"],
        "valid_response": valid,
        "expected_content": content == expected,
        "error": error,
        "stage_header": timing,
        "id": response.headers.get("X-Gateway-Request-ID") if status is not None else None,
        "tenant": item["tenant"],
        "kind": item["kind"],
    }


async def setup(
    app: FastAPI, client: httpx.AsyncClient, mode: Mode, names: tuple[str, ...]
) -> tuple[
    dict[str, UUID],
    dict[str, dict[str, str]],
]:
    config: Settings = app.state.settings
    admin = {"Authorization": f"Bearer {config.admin_token.get_secret_value()}"}
    tenants = {}
    headers = {}
    database: Database = app.state.database
    for name in names:
        slug = f"perf-{uuid4().hex}"
        response = await client.post(
            "/admin/tenants", json={"name": slug, "slug": slug}, headers=admin
        )
        response.raise_for_status()
        tenant = UUID(response.json()["id"])
        tenants[name] = tenant
        async with database.sessions.begin() as session:
            await session.execute(
                update(Tenant)
                .where(Tenant.id == tenant)
                .values(
                    cache_mode=mode.cache,
                    routing_mode=mode.routing,
                    routing_engine=mode.engine,
                    cascade_mode=mode.cascade,
                    monthly_budget=1000,
                    budget_enforcement="hard",
                    rpm_limit=100000,
                )
            )
        response = await client.post(
            f"/admin/tenants/{tenant}/keys", json={"name": "benchmark"}, headers=admin
        )
        response.raise_for_status()
        headers[name] = {"Authorization": "Bearer " + response.json()["key"]}
    return tenants, headers


async def window(
    client: httpx.AsyncClient,
    items: list[WorkItem],
    headers: dict[str, dict[str, str]],
    model: str,
    concurrency: int,
    app: FastAPI | None,
    tenants: dict[str, UUID] | None = None,
) -> tuple[list[dict[str, Any]], float]:
    samples: list[dict[str, Any]] = []
    began = time.perf_counter()
    for generation, group in groupby(items, key=lambda item: item["generation"]):
        if generation and app is not None:
            assert tenants is not None
            await app.state.cache.flush()
            config: Settings = app.state.settings
            admin = {"Authorization": "Bearer " + config.admin_token.get_secret_value()}
            for identity in tenants.values():
                result = await client.post(
                    "/admin/cache/invalidate",
                    headers=admin,
                    json={"scope": "tenant", "tenant_id": str(identity)},
                )
                result.raise_for_status()
        iterator = iter(group)

        async def worker(pending: Iterator[WorkItem]) -> None:
            for item in pending:
                request_headers = headers[item["tenant"]].copy()
                if item["bypass"]:
                    request_headers["X-Gateway-Cache-Control"] = "bypass"
                samples.append(await sample(client, item, model, request_headers))

        await asyncio.gather(*(worker(iterator) for _ in range(concurrency)))
    return sorted(samples, key=lambda row: row["index"]), time.perf_counter() - began


async def records(
    app: FastAPI,
    tenants: dict[str, UUID],
    samples: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    await app.state.usage_logger.flush()
    await app.state.cache.flush()
    database: Database = app.state.database
    async with database.sessions() as session:
        query = select(RequestLog).where(RequestLog.tenant_id.in_(tenants.values()))
        if samples is not None:
            query = query.where(
                RequestLog.id.in_([UUID(row["id"]) for row in samples if row["id"]])
            )
        rows = list(await session.scalars(query))
    hits = [row for row in rows if row.cache_status in {"hit_exact", "hit_semantic"}]
    misses = [row for row in rows if row.cache_status == "miss"]
    persisted = {str(row.id): row for row in rows}
    controls: Counter[str] = Counter()
    for sample in samples or []:
        row = persisted.get(sample["id"])
        if row is None:
            controls["missing"] += 1
            continue
        if row.tenant_id != tenants[sample["tenant"]]:
            controls["wrong_tenant"] += 1
        if row.cache_status == "hit_exact" and sample["kind"] in {
            "settings",
            "other-tenant",
            "volatile",
            "bypass",
            "generation",
        }:
            controls["unexpected_exact_hit:" + sample["kind"]] += 1
        sample["cache_status"] = row.cache_status
        sample["resolved_model"] = row.resolved_model
    active = 0
    async with Redis.from_url(ADMISSION_REDIS) as redis:
        for tenant in tenants.values():
            prefix = app.state.limits.base(tenant)
            async for key in redis.scan_iter(match=prefix + ":budget:*:reservations"):
                active += int(await redis.execute_command("HLEN", key))
            active += sum([1 async for _ in redis.scan_iter(match=prefix + ":rate-reservation:*")])
    cost = sum((row.cost for row in rows), Decimal(0))
    baseline_cost = sum((row.baseline_cost or Decimal(0) for row in rows), Decimal(0))
    cache_savings = sum((row.saved_cost or Decimal(0) for row in hits), Decimal(0))
    return {
        "persisted_rows": len(rows),
        "accounted_attempts": sum(row.attempts for row in rows),
        "estimated_rows": sum(row.usage_estimated for row in rows),
        "known_input_tokens": sum(row.prompt_tokens for row in rows if not row.usage_estimated),
        "known_output_tokens": sum(
            row.completion_tokens for row in rows if not row.usage_estimated
        ),
        "cache_status": dict(Counter(row.cache_status or "unset" for row in rows)),
        "cache_skip_reasons": dict(Counter(row.cache_skip_reason or "unset" for row in rows)),
        "cache_hit_latency_ms": percentiles([float(row.latency_ms) for row in hits]),
        "cache_miss_latency_ms": percentiles([float(row.latency_ms) for row in misses]),
        "cache_hit_samples_ms": [float(row.latency_ms) for row in hits],
        "cache_miss_samples_ms": [float(row.latency_ms) for row in misses],
        "nonzero_cost_cache_hits": sum(row.cost != 0 for row in hits),
        "routing_distribution": dict(Counter(row.routed_tier or "unset" for row in rows)),
        "quality_verdicts": dict(Counter(row.quality_verdict or "unset" for row in rows)),
        "cascade_outcomes": dict(Counter(row.cascade_outcome or "unset" for row in rows)),
        "evaluation_latency_us": percentiles(
            [
                float(row.evaluation_latency_us)
                for row in rows
                if row.evaluation_latency_us is not None
            ]
        ),
        "fallbacks": sum(row.fallback_used for row in rows),
        "judge_invocations": sum(row.judge_used is True for row in rows),
        "cascade_overhead": str(sum(row.cost_cascade_overhead or 0 for row in rows)),
        "notional_cost": str(cost),
        "baseline_snapshotted": sum(row.baseline_snapshotted for row in rows),
        "notional_baseline_cost": str(baseline_cost),
        "notional_cache_savings": str(cache_savings),
        "notional_total_savings": str(baseline_cost - cost),
        "notional_routing_cascade_savings": str(baseline_cost - cost - cache_savings),
        "active_reservations_after_flush": active,
        "cache_control_mismatches": dict(controls),
        "observed_cache_hit_rate": len(hits) / len(rows) if rows else None,
    }


def summary(samples: list[dict[str, Any]], seconds: float) -> dict[str, Any]:
    successes = [row for row in samples if row["valid_response"]]
    failures = Counter(
        row["error"] or f"http_{row['status']}" for row in samples if not row["valid_response"]
    )
    policy = sum(failures[code] for code in ("rate_limit_exceeded", "insufficient_quota"))
    stages: dict[str, list[float]] = {}
    for row in successes:
        if row["stage_header"]:
            for stage in row["stage_header"].split(", "):
                name, _, value = stage.partition(";dur=")
                stages.setdefault(name, []).append(float(value))
    return {
        "requests": len(samples),
        "successful": len(successes),
        "scripted_rejection_responses": sum(
            row.get("expected_content") is False for row in successes
        ),
        "policy_rejections": policy,
        "unexpected_failures": len(samples) - len(successes) - policy,
        "failures": dict(failures),
        "seconds": seconds,
        "request_rate_rps": len(samples) / seconds,
        "successful_rps": len(successes) / seconds,
        "latency_ms": percentiles([row["elapsed_ms"] for row in successes]),
        "ttft_ms": percentiles([row["ttft_ms"] for row in successes if row["ttft_ms"] is not None]),
        "stream_completion_ms": percentiles(
            [row["elapsed_ms"] for row in successes if row["streaming"]]
        ),
        "inter_chunk_ms": percentiles([gap for row in successes for gap in row["inter_chunk_ms"]]),
        "stage_header_ms": {name: percentiles(values) for name, values in stages.items()},
    }


async def experiment(args: argparse.Namespace, config: Settings, upstream: Upstream) -> None:
    gateway = create_app(config)
    report = evidence(
        args.suite,
        "B" if CONTAINER else "A",
        {
            "gateway_workers": 1,
            "gateway_instances": 1,
            "database": "isolated gateway_perf",
            "mock_provider": "in-process deterministic TCP OpenAI-compatible endpoint",
            "process_layout": "One Python process and event loop for generator, gateway and mock",
            "mock_tier_prices_per_million": PRICES,
            "mock_usage_per_completion": USAGE,
            "seed": SEED,
            "warmup_requests": 10,
            "pairs": args.pairs,
            "db_pool_size": config.db_pool_size,
            "db_max_overflow": config.db_max_overflow,
            "redis_command_timeout": config.redis_command_timeout,
            "redis_connect_timeout": config.redis_connect_timeout,
            "cache_command_timeout": config.cache_command_timeout,
            "redis_pool_size": config.redis_pool_size,
            "redis_fail_open": config.redis_fail_open,
            "workers": 1,
            "admission": "fail closed",
            "gateway_http_max_connections": config.http_max_connections,
            "gateway_http_max_keepalive_connections": config.http_max_keepalive_connections,
            "cache_embedder": config.cache_embedder,
        },
    )
    if CONTAINER:
        report["commit"] = os.environ["PERFORMANCE_COMMIT"]
        report["tracked_tree_clean"] = os.environ.get("PERFORMANCE_TREE_CLEAN") == "1"
        report["environment"]["warnings"] = [
            warning
            for warning in report["environment"]["warnings"]
            if warning != "docker_daemon_unavailable"
        ]
        report["environment"]["host_preflight"] = "environment.json"
    output = args.output or REPORTS / f"{args.suite}.json"
    async with serve(upstream.app()) as mock_url:
        config.openai_base_url = mock_url + "/v1"
        async with serve(gateway) as gateway_url:
            async with httpx.AsyncClient(base_url=gateway_url, trust_env=False) as control:
                (await control.get("/readyz")).raise_for_status()
                await asyncio.sleep(1)
            database: Database = gateway.state.database
            async with database.sessions() as session:
                report["postgres_version"] = await session.scalar(text("SHOW server_version"))
                report["fixture_initial_rows"] = await session.scalar(
                    text("SELECT count(*) FROM request_logs")
                )
            for label, url in (("admission", ADMISSION_REDIS), ("cache", CACHE_REDIS)):
                async with Redis.from_url(url) as redis:
                    report[f"{label}_redis_version"] = (await redis.info("server"))["redis_version"]
            report["cases"] = []
            write_json(output, report)
            for case in cases(args):
                baseline, candidate, items, delay, concurrency, name = case
                upstream.delay_ms = delay
                upstream.tiered = args.suite in {"comparative-benchmark", "routing", "cascade"}
                result: dict[str, Any] = {
                    "name": name,
                    "concurrency": concurrency,
                    "mock_latency_ms": delay,
                    "tiered_latency": upstream.tiered,
                    "requests": len(items),
                    "trials": [],
                    "baseline_mode": asdict(baseline),
                    "candidate_mode": asdict(candidate),
                }
                report["cases"].append(result)
                for pair, order in enumerate(paired_order(SEED, args.pairs)):
                    completed = {}
                    for arm in order:
                        mode = baseline if arm == "baseline" else candidate
                        raw, trial = await arm_trial(
                            gateway, gateway_url, mock_url, upstream, mode, items, concurrency
                        )
                        raw_dir = output.parent / "raw" / output.stem
                        raw_dir.mkdir(parents=True, exist_ok=True)
                        raw_file = raw_dir / f"{name}-{pair}-{arm}.json.gz"
                        compressed = gzip.compress(
                            json_bytes(
                                {
                                    "samples": raw,
                                    "experiment": {
                                        key: report[key]
                                        for key in (
                                            "baseline_commit",
                                            "commit",
                                            "timestamp",
                                            "topology",
                                            "scenario",
                                        )
                                    },
                                }
                            ),
                            mtime=0,
                        )
                        raw_file.write_bytes(compressed)
                        trial.update(
                            pair=pair,
                            arm=arm,
                            raw=str(raw_file.relative_to(output.parent)),
                            sha256=hashlib.sha256(compressed).hexdigest(),
                        )
                        result["trials"].append(trial)
                        completed[arm] = trial
                        write_json(output, report)
                    if all(trial["valid"] for trial in completed.values()):
                        left, right = completed["baseline"], completed["candidate"]
                        right["provider_call_reduction"] = reduction(
                            left["provider_calls"], right["provider_calls"]
                        )
                result["paired"] = paired_metrics(result["trials"])
                write_json(output, report)


def paired_metrics(trials: list[dict[str, Any]]) -> dict[str, Any]:
    by_pair: dict[int, dict[str, Any]] = {}
    for trial in trials:
        if trial["valid"] and trial["latency_ms"]:
            by_pair.setdefault(trial["pair"], {})[trial["arm"]] = trial
    complete = [
        (arms["baseline"], arms["candidate"]) for arms in by_pair.values() if len(arms) == 2
    ]
    return {
        "mean_latency_ms": paired_change(
            [(a["latency_ms"]["mean"], b["latency_ms"]["mean"]) for a, b in complete], SEED
        ),
        "window_p95_ms": paired_change(
            [(a["latency_ms"]["p95"], b["latency_ms"]["p95"]) for a, b in complete], SEED
        ),
        "successful_rps": paired_change(
            [(a["successful_rps"], b["successful_rps"]) for a, b in complete], SEED
        ),
        "ttft_mean_ms": paired_change(
            [
                (a["ttft_ms"]["mean"], b["ttft_ms"]["mean"])
                for a, b in complete
                if a["ttft_ms"] and b["ttft_ms"]
            ],
            SEED,
        ),
    }


async def arm_trial(
    app: FastAPI,
    gateway_url: str,
    mock_url: str,
    upstream: Upstream,
    mode: Mode,
    items: list[WorkItem],
    concurrency: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    upstream.reject_percent = mode.reject_percent
    model = "auto" if mode.routing == "on" else "powerful"
    limits = httpx.Limits(max_connections=100, max_keepalive_connections=20)
    async with httpx.AsyncClient(base_url=gateway_url, limits=limits, trust_env=False) as control:
        if mode.direct:
            tenants: dict[str, UUID] = {}
            headers: dict[str, dict[str, str]] = {"a": {}, "b": {}}
            warm_headers = headers
        else:
            tenants, headers = await setup(app, control, mode, ("a", "b"))
            _, warm_headers = await setup(app, control, mode, ("a", "b"))
        async with httpx.AsyncClient(
            base_url=mock_url if mode.direct else gateway_url,
            limits=limits,
            trust_env=False,
            timeout=10,
        ) as client:
            warm_items = trace(SEED + 1, "exact-0", 10)
            warm_items = [{**row, "streaming": items[0]["streaming"]} for row in warm_items]
            warm, warm_seconds = await window(
                client, warm_items, warm_headers, model, concurrency, None
            )
            primed = 0
            if mode.preload:
                eligible = [
                    item for item in items if item["generation"] == 0 and item["kind"] == "unique"
                ]
                preload, _ = await window(client, eligible, headers, model, 1, None)
                primed = sum(item["valid_response"] for item in preload)
            await app.state.usage_logger.flush()
            await app.state.cache.flush()
            calls = upstream.calls
            metrics = app.state.redis_metrics
            before = metrics.commands.copy()
            cache_before = app.state.cache.counters.copy()
            drops_before = app.state.usage_logger.dropped_records
            limits_before = app.state.limits.counters.copy()
            rss_before = (await asyncio.to_thread(read_values, "/proc/self/status")).get("VmRSS")
            started_cpu = time.process_time()
            started_utc = datetime.now(UTC)
            samples, seconds = await window(
                client,
                items,
                headers,
                model,
                concurrency,
                None if mode.direct else app,
                tenants,
            )
            ended_utc = datetime.now(UTC)
            drift_seconds = abs((ended_utc - started_utc).total_seconds() - seconds)
            cpu_seconds = time.process_time() - started_cpu
            rss_after = (await asyncio.to_thread(read_values, "/proc/self/status")).get("VmRSS")
            count = upstream.calls - calls
            accounted = await records(app, tenants, samples) if tenants else None
            commands = dict(metrics.commands - before) if tenants else {}
            cache_counts = dict(app.state.cache.counters - cache_before) if tenants else {}
            limit_counts = dict(app.state.limits.counters - limits_before) if tenants else {}
    batch = summary(samples, seconds)
    healthy = all(row["valid_response"] for row in warm)
    contract = not any(
        row["status"] == 200
        and (not row["valid_response"] or (not mode.reject_percent and not row["expected_content"]))
        for row in samples
    )
    reasons = invalid_reasons(
        expected=len(items),
        observed=len(samples),
        dropped=0,
        healthy=healthy,
        semantics_match=contract,
    )
    if drift_seconds > CLOCK_DRIFT_LIMIT:
        reasons.append("clock_discontinuity")
    batch.update(
        started_utc=started_utc.isoformat(),
        ended_utc=ended_utc.isoformat(),
        clock_drift_seconds=drift_seconds,
        process_rss_before_kib=int(rss_before.split()[0]) if rss_before else None,
        process_rss_after_kib=int(rss_after.split()[0]) if rss_after else None,
        mode=asdict(mode),
        warmup_seconds=warm_seconds,
        preload_successful=primed,
        warmup_failures=[row for row in warm if not row["valid_response"]],
        provider_calls=count,
        accounting=accounted,
        redis_commands=commands,
        redis_commands_per_request=sum(commands.values()) / len(items) if tenants else None,
        cache_counters=cache_counts,
        admission_counters=limit_counts,
        usage_drops=app.state.usage_logger.dropped_records - drops_before,
        process_cpu_core_percent=100 * cpu_seconds / seconds,
        invalid_reasons=reasons,
        valid=not reasons,
    )
    return samples, batch


def cases(args: argparse.Namespace) -> Iterator[tuple[Mode, Mode, list[WorkItem], int, int, str]]:
    if args.suite == "gateway-overhead":
        for delay in args.delays:
            for concurrency in args.concurrencies:
                for stream in (False, True):
                    items: list[WorkItem] = [
                        {**row, "streaming": stream}
                        for row in trace(SEED, "exact-0", args.requests)
                    ]
                    yield (
                        MODES["direct"],
                        MODES["basic"],
                        items,
                        delay,
                        concurrency,
                        f"{delay}ms-c{concurrency}-stream{int(stream)}",
                    )
    elif args.suite == "exact-cache":
        for repeats in args.repeat_profiles:
            cache_mode = Mode(cache="exact", preload=args.warm_cache)
            baseline_mode = Mode(preload=args.warm_cache)
            yield (
                baseline_mode,
                cache_mode,
                trace(SEED, f"exact-{repeats}", args.requests),
                50,
                args.concurrencies[0],
                f"repeats-{repeats}",
            )
    elif args.suite == "comparative-benchmark":
        for name in args.comparative_modes:
            yield (
                replace(MODES["basic"], reject_percent=30),
                replace(MODES[name], reject_percent=30),
                trace(SEED, "mixed", args.requests),
                50,
                args.concurrencies[0],
                name,
            )
    elif args.suite == "routing":
        for name in ("rules", "routing-shadow", "ml"):
            yield (
                MODES["basic"],
                MODES[name],
                trace(SEED, "mixed", args.requests),
                50,
                args.concurrencies[0],
                name,
            )
    elif args.suite == "cascade":
        for rate in (0, 10, 30, 60, 100):
            mode = Mode(routing="on", cascade="on", reject_percent=rate)
            yield (
                Mode(routing="on", reject_percent=rate),
                mode,
                trace(SEED, "mixed", args.requests),
                50,
                args.concurrencies[0],
                f"reject-{rate}",
            )
        yield (
            MODES["rules"],
            Mode(routing="on", cascade="shadow"),
            trace(SEED, "mixed", args.requests),
            50,
            args.concurrencies[0],
            "shadow",
        )


@contextmanager
def benchmark_configuration() -> Iterator[Settings]:
    os.environ["NO_PROXY"] = "127.0.0.1,localhost"
    logging.getLogger("uvicorn").setLevel(logging.WARNING)
    with TemporaryDirectory(prefix="gateway-perf-") as directory:
        yield build_configuration(Path(directory) / "models.json")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "suite",
        choices=("gateway-overhead", "exact-cache", "comparative-benchmark", "routing", "cascade"),
    )
    parser.add_argument("--pairs", type=int, default=PRIMARY_PAIRS, choices=range(1, 21))
    parser.add_argument(
        "--requests", type=int, default=1000, choices=range(1, 10001), metavar="COUNT"
    )
    parser.add_argument(
        "--delays", nargs="+", type=int, default=[0, 50, 300], choices=range(0, 301), metavar="MS"
    )
    parser.add_argument(
        "--concurrencies",
        nargs="+",
        type=int,
        default=[1, 5, 10, 20, 50],
        choices=range(1, 51),
        metavar="N",
    )
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--repeat-profiles", nargs="+", type=int, choices=PROFILES, default=PROFILES
    )
    parser.add_argument(
        "--comparative-modes",
        nargs="+",
        choices=("direct", "exact", "semantic-experimental", "rules", "cascade", "supported"),
        default=("direct", "exact", "rules", "cascade", "supported"),
    )
    parser.add_argument(
        "--warm-cache", action="store_true", help="Prime first-generation exact keys"
    )
    args = parser.parse_args()
    with benchmark_configuration() as config:
        asyncio.run(experiment(args, config, Upstream(0)))


def build_configuration(models: Path) -> Settings:
    write_json(
        models,
        {
            "models": [
                {
                    "name": tier,
                    "provider": "openai",
                    "upstream_model": tier,
                    "tier": tier,
                    "enabled": True,
                    "context_window": 32000,
                    "supports_json_mode": True,
                    "input_price_per_1m": prices[0],
                    "output_price_per_1m": prices[1],
                }
                for tier, prices in PRICES.items()
            ]
        },
    )
    prefix = "perf-" + uuid4().hex
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        app_env="test",
        database_url=SecretStr(DATABASE),
        redis_url=SecretStr(ADMISSION_REDIS),
        cache_redis_url=SecretStr(CACHE_REDIS),
        redis_prefix=prefix,
        cache_redis_prefix=prefix,
        redis_fail_open=False,
        admin_token=SecretStr(secrets.token_urlsafe(36)),
        key_hash_secret=SecretStr(secrets.token_urlsafe(36)),
        openai_api_key=SecretStr("isolated-local-mock"),
        openai_base_url="http://127.0.0.1:1/v1",
        groq_api_key=None,
        gemini_api_key=None,
        models_path=models,
        log_level="INFO",
        metrics_mode="route",
        server_timing_enabled=True,
        cache_embedder="fake",
        dashboard_rollup_interval_seconds=60,
    )


if __name__ == "__main__":
    main()
