"""Bounded per-process Redis diagnostics; never stores commands' arguments or credentials."""

import asyncio
import time
from collections import Counter, deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

import anyio

from app.observability.context import observe


@dataclass
class RequestRedisMetrics:
    request_id: str
    started: float = field(default_factory=time.perf_counter)
    commands: list[dict[str, Any]] = field(default_factory=list)
    provider_started: bool = False
    response_sent: bool = False
    completed: bool = False
    status: int = 0
    database_queries: int = 0

    def phase(self) -> str:
        if self.response_sent:
            return "after_response"
        return "after_provider" if self.provider_started else "before_provider"

    def snapshot(self) -> dict[str, Any]:
        phases = Counter(command["phase"] for command in self.commands)
        return {
            "request_id": self.request_id,
            "status": self.status,
            "completed": self.completed,
            "command_count": len(self.commands),
            "total_wait_ms": sum(command["wait_ms"] for command in self.commands),
            "by_phase": dict(phases),
            "commands": list(self.commands),
            "database_queries": self.database_queries,
        }


CURRENT: ContextVar[RequestRedisMetrics | None] = ContextVar("redis_request_metrics", default=None)
OPERATION: ContextVar[str] = ContextVar("redis_operation", default="")


@contextmanager
def bind(metrics: RequestRedisMetrics | None) -> Iterator[None]:
    token = CURRENT.set(metrics)
    try:
        yield
    finally:
        CURRENT.reset(token)


def provider_started() -> None:
    current = CURRENT.get()
    if current is not None:
        current.provider_started = True


class RedisMetrics:
    def __init__(self, capacity: int = 1000) -> None:
        self.recent: deque[RequestRedisMetrics] = deque(maxlen=capacity)
        self.commands: Counter[str] = Counter()
        self.wait_ms = 0.0

    def record(self, command: str, elapsed_ms: float, accounting_stage: str | None = None) -> None:
        operation = OPERATION.get() or command.lower()
        stage = accounting_stage or (
            "admission" if operation in ("combined", "top_up", "rate", "budget") else "settle"
        )
        observe("redis_duration_seconds", elapsed_ms / 1000, stage)
        self.commands[operation + ":" + command] += 1
        self.wait_ms += elapsed_ms
        current = CURRENT.get()
        if current is not None:
            current.commands.append(
                {
                    "operation": operation,
                    "command": command,
                    "phase": current.phase(),
                    "wait_ms": elapsed_ms,
                }
            )

    def snapshot(self, limit: int = 50) -> dict[str, Any]:
        return {
            "commands": dict(self.commands),
            "total_wait_ms": self.wait_ms,
            "recent_requests": [row.snapshot() for row in list(self.recent)[-limit:]],
        }


class RedisMetricsMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["path"] not in (
            "/v1/chat/completions",
            "/customer/playground",
        ):
            await self.app(scope, receive, send)
            return
        # Wrap the error-response middleware too, so unexpected 500s are delivered
        # before settlement. RequestIDMiddleware initializes the ID inside this call.
        metrics = RequestRedisMetrics("")
        scope["app"].state.redis_metrics.recent.append(metrics)

        async def traced_send(message: Any) -> None:
            await send(message)
            metrics.request_id = str(scope["state"]["gateway_request_id"])
            if message["type"] == "http.response.start":
                metrics.status = message["status"]
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                metrics.response_sent = True

        with bind(metrics):
            try:
                await self.app(scope, receive, traced_send)
            finally:
                metrics.request_id = str(scope["state"]["gateway_request_id"])
                try:
                    accounting = scope["state"].get("accounting")
                    if accounting is not None and accounting.defer_finish:
                        with anyio.CancelScope(shield=True):
                            accounting.delivered(metrics.response_sent)
                            await accounting.observe_cache_write()
                            if accounting.defer_reconcile:
                                await accounting.settle()
                            else:
                                accounting.finish(accounting.error)
                finally:
                    slot = scope["state"].get("byok_slot")
                    if slot is not None:
                        redis = scope["app"].state.redis
                        with anyio.CancelScope(shield=True):
                            try:
                                async with asyncio.timeout(1):
                                    if await redis.lease_command("ZREM", *slot) is None:
                                        redis.counters["lease_release_failed"] += 1
                            except Exception:
                                # Lease expiration recovers slots after transport failure.
                                redis.counters["lease_release_failed"] += 1
                    metrics.completed = True
