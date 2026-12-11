"""Resumable gateway dogfooding with explicit call and daily guards."""

import argparse
import asyncio
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from app.eval.routing_dataset import Prompt, load
from app.eval.verifiers import verify
from app.providers.errors import parse_retry_after
from app.registry.models import ModelRegistry
from app.schemas.chat import ChatRequest
from app.services.cost import calculate_cost, estimate_usage


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    lines = path.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            # A killed append may leave one partial tail; never ignore interior corruption.
            if i != len(lines) - 1:
                raise
    return rows


def append(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Repair only an interrupted final append before adding another record.
    if path.exists():
        with path.open("rb+") as file:
            data = file.read()
            if data and not data.endswith(b"\n"):
                tail = data.rsplit(b"\n", 1)[-1]
                try:
                    json.loads(tail)
                    file.seek(0, 2)
                    file.write(b"\n")
                except json.JSONDecodeError:
                    file.truncate(len(data) - len(tail))
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(row, allow_nan=False) + "\n")
        file.flush()
        os.fsync(file.fileno())


class Pacer:
    """Conservative capacity-one request bucket and token-debt bucket.

    Reservations serialize; request size consumes TPM capacity before dispatch.
    Sleeping is asynchronous and injectable for tests. No initial burst.
    """

    def __init__(
        self,
        rpm: float,
        tpm: float,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if rpm <= 0 or tpm <= 0:
            raise ValueError("RPM and TPM must be positive")
        self.rpm, self.tpm, self.sleep, self.clock = rpm, tpm, sleep, clock
        self.next_request = self.next_tokens = clock()
        self.lock = asyncio.Lock()

    async def acquire(self, tokens: int) -> None:
        if tokens > self.tpm:
            raise ValueError("One request exceeds TPM; reduce max_tokens or increase TPM")
        async with self.lock:
            delay = max(self.next_request, self.next_tokens) - self.clock()
            if delay > 0:
                await self.sleep(delay)
            now = self.clock()
            self.next_request = now + 60 / self.rpm
            self.next_tokens = now + 60 * tokens / self.tpm


class Collector:
    def __init__(
        self,
        client: httpx.AsyncClient,
        registry: ModelRegistry,
        mapping: dict[str, str],
        out: Path,
        *,
        key: str,
        max_calls: int,
        daily_cap: int,
        rpm: float,
        tpm: float,
        concurrency: int = 1,
        daily_state: Path | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if max_calls < 0 or daily_cap < 0 or concurrency < 1:
            raise ValueError("Caps must be nonnegative and concurrency positive")
        self.client, self.registry, self.mapping, self.out = client, registry, mapping, out
        self.key, self.max_calls, self.daily_cap = key, max_calls, daily_cap
        self.daily_state = daily_state or out.parent / "daily-ledger.jsonl"
        self.pacer = Pacer(rpm, tpm, sleep)
        self.sleep, self.concurrency = sleep, concurrency
        self.calls = 0
        self.guard = asyncio.Lock()
        self.write_lock = asyncio.Lock()
        self.today = datetime.now(UTC).date().isoformat()
        self.used = sum(r["date"] == self.today for r in read_jsonl(self.daily_state))
        self.completed = {
            (r["prompt_id"], r["tier"], r["model"])
            for r in read_jsonl(out)
            if r.get("http_status") == 200
        }

    def pending(self, corpus: list[Prompt]) -> list[tuple[Prompt, str, str, int]]:
        return [
            (
                r,
                tier,
                model,
                estimate_usage(ChatRequest(model=model, messages=r.messages), "").prompt_tokens
                + int(r.metadata.get("max_tokens", 256)),
            )
            for r in corpus
            for tier, model in self.mapping.items()
            if (r.id, tier, model) not in self.completed
        ]

    def dry_run(self, corpus: list[Prompt]) -> dict[str, Any]:
        pending = self.pending(corpus)
        calls = min(len(pending), self.max_calls, max(0, self.daily_cap - self.used))
        tokens = sum(row[3] for row in pending[:calls])
        return {
            "pending_calls": len(pending),
            "batch_calls": calls,
            "estimated_tokens": tokens,
            "estimated_seconds": max(calls * 60 / self.pacer.rpm, tokens * 60 / self.pacer.tpm),
            "notional_cost_note": "Configured prices are notional for free-tier usage; "
            "no calls made.",
        }

    async def reserve_call(self) -> bool:
        async with self.guard:
            today = datetime.now(UTC).date().isoformat()
            if today != self.today:
                self.today, self.used = today, 0
            if self.calls >= self.max_calls or self.used >= self.daily_cap:
                return False
            # Durable guard BEFORE sending, so an interrupted call still counts.
            await asyncio.to_thread(
                append,
                self.daily_state,
                {"date": today, "reserved_at": datetime.now(UTC).isoformat()},
            )
            self.calls += 1
            self.used += 1
            return True

    async def collect_item(self, item: tuple[Prompt, str, str, int]) -> None:
        record, tier, model, tokens = item
        entry = self.registry.resolve(model)
        for attempt in range(6):
            await self.pacer.acquire(tokens)
            if not await self.reserve_call():
                return
            started = time.perf_counter()
            row: dict[str, Any] = {
                "prompt_id": record.id,
                "tier": tier,
                "model": model,
                "date": self.today,
                "attempt": attempt + 1,
                "http_status": 0,
                "error_type": None,
                "text": "",
                "finish_reason": None,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "model_used": None,
                "gateway_request_id": None,
                "notional_cost": "0",
            }
            retry_after = 0.0
            try:
                response = await self.client.post(
                    "/v1/chat/completions",
                    headers={
                        "Authorization": "Bearer " + self.key,
                        "X-Gateway-Cache-Control": "bypass",
                    },
                    json={
                        "model": model,
                        "messages": [m.model_dump() for m in record.messages],
                        "temperature": 0,
                        "max_tokens": record.metadata.get("max_tokens", 256),
                    },
                )
                row["http_status"] = response.status_code
                row["gateway_request_id"] = response.headers.get("X-Request-ID")
                retry_after = (
                    parse_retry_after(response.headers.get("Retry-After"), time.time()) or 0
                )
                if response.status_code == 200:
                    body = response.json()
                    choice = body["choices"][0]
                    usage = body["usage"]
                    row.update(
                        text=choice["message"].get("content") or "",
                        finish_reason=choice.get("finish_reason"),
                        prompt_tokens=usage["prompt_tokens"],
                        completion_tokens=usage["completion_tokens"],
                        model_used=response.headers.get("X-Gateway-Model", body.get("model")),
                    )
                    deployment_id = response.headers.get("X-Gateway-Deployment")
                    actual = next(
                        (
                            m.target(d)
                            for m in self.registry.models
                            for d in m.routes()
                            if d.id == deployment_id
                        ),
                        entry,
                    )
                    row["resolved_model"] = actual.name
                    row["resolved_tier"] = actual.tier
                    row["deployment_id"] = deployment_id
                    row["fallback_used"] = response.headers.get("X-Gateway-Fallback-Used") == "true"
                    row["notional_cost"] = str(
                        calculate_cost(
                            row["prompt_tokens"],
                            row["completion_tokens"],
                            actual.input_price_per_1m,
                            actual.output_price_per_1m,
                        )
                    )
                    row["verification"] = asdict(verify(row["text"], record.verifier))
                else:
                    row["error_type"] = "http_" + str(response.status_code)
            except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
                row["http_status"] = 0
                row["error_type"] = type(exc).__name__  # No URLs, headers or keys in errors.
            row["latency_ms"] = (time.perf_counter() - started) * 1000
            async with self.write_lock:
                await asyncio.to_thread(append, self.out, row)
            if row["http_status"] == 200:
                self.completed.add((record.id, tier, model))
                return
            if row["http_status"] not in (0, 429) and row["http_status"] < 500:
                return
            if self.calls >= self.max_calls or self.used >= self.daily_cap:
                return
            await self.sleep(max(retry_after, min(60, 2**attempt)))

    async def run(self, corpus: list[Prompt]) -> dict[str, Any]:
        queue = iter(self.pending(corpus))

        async def worker() -> None:
            while self.calls < self.max_calls and self.used < self.daily_cap:
                item = next(queue, None)
                if item is None:
                    return
                await self.collect_item(item)

        await asyncio.gather(*(worker() for _ in range(self.concurrency)))
        return {"calls": self.calls, "daily_used": self.used, "completed": len(self.completed)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--models", type=Path, default=Path("models.yaml"))
    parser.add_argument("--tiers", default="small,medium,powerful")
    parser.add_argument("--tier-model", action="append", default=[], help="Repeat: small=alias")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--daily-state", type=Path)
    parser.add_argument("--max-calls", type=int, required=True)
    parser.add_argument("--rpm", type=float, required=True)
    parser.add_argument("--tpm", type=float, required=True)
    parser.add_argument("--daily-cap", type=int, required=True)
    parser.add_argument("--concurrency", type=int, default=1)
    parser.add_argument("--url", default=os.getenv("GATEWAY_URL", "http://127.0.0.1:8000"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    registry = ModelRegistry.load(args.models)
    explicit = dict(value.split("=", 1) for value in args.tier_model)
    mapping = {}
    for tier in args.tiers.split(","):
        candidates = sorted(
            (m for m in registry.models if m.enabled and m.routing and m.tier == tier),
            key=lambda m: (m.route_priority, m.name),
        )
        if not candidates or tier not in ("small", "medium", "powerful"):
            parser.error(f"No configured model for tier {tier}")
        alias = explicit.get(tier, candidates[0].name)
        if registry.resolve(alias).tier != tier or alias == "auto":
            parser.error("Tier mapping must use an explicit alias of that tier")
        mapping[tier] = alias
    key = os.getenv("GATEWAY_TENANT_KEY", "")
    if not args.dry_run and not key:
        parser.error("Set GATEWAY_TENANT_KEY; never pass keys as command arguments")

    async def run() -> None:
        async with httpx.AsyncClient(base_url=args.url, timeout=120) as client:
            collector = Collector(
                client,
                registry,
                mapping,
                args.out,
                key=key,
                max_calls=args.max_calls,
                daily_cap=args.daily_cap,
                rpm=args.rpm,
                tpm=args.tpm,
                concurrency=args.concurrency,
                daily_state=args.daily_state,
            )
            corpus = load(args.corpus)
            print(
                json.dumps(
                    collector.dry_run(corpus) if args.dry_run else await collector.run(corpus)
                )
            )

    asyncio.run(run())


if __name__ == "__main__":
    main()
