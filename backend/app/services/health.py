"""Passive deployment health. All store operations are atomic on one asyncio event loop.

The asynchronous protocol also permits a future shared store to perform network I/O.
No operation in the in-memory implementation yields while mutating state.
"""

import logging
import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

State = Literal["CLOSED", "OPEN", "HALF_OPEN"]


class HealthConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    enabled: bool = True
    consecutive_failures: int = Field(default=3, gt=0)
    window_size: int = Field(default=100, gt=0)
    minimum_requests: int = Field(default=10, gt=0)
    failure_rate: float = Field(default=0.5, gt=0, le=1)
    cooldown_seconds: float = Field(default=10, gt=0)
    max_cooldown_seconds: float = Field(default=300, gt=0)
    healthy_reset_seconds: float = Field(default=60, gt=0)
    probe_concurrency: int = Field(default=1, gt=0)
    probe_successes: int = Field(default=2, gt=0)
    rate_limit_seconds: float = Field(default=1, gt=0)
    rate_limit_max_seconds: float = Field(default=30, gt=0)
    auth_cooldown_seconds: float = Field(default=300, gt=0)
    last_resort_wait_seconds: float = Field(default=0.1, gt=0)
    ewma_alpha: float = Field(default=0.2, gt=0, le=1)
    exploration_probability: float = Field(default=0.05, ge=0, le=1)


@dataclass(frozen=True)
class Outcome:
    error: str | None = None
    latency_ms: float = 0
    ttft_ms: float | None = None
    chunks: int = 0
    bytes: int = 0
    retry_after: float | None = None


@dataclass
class Health:
    state: State = "CLOSED"
    inflight: int = 0
    probes: int = 0
    successes: int = 0
    consecutive_failures: int = 0
    trips: int = 0
    until: float = 0
    changed_at: float = 0
    healthy_since: float | None = None
    disabled: bool = False
    last_error: str | None = None
    latency_ewma: float | None = None
    recent: deque[bool] = field(default_factory=deque)
    counters: Counter[str] = field(default_factory=Counter)
    generation: int = 0
    override_epoch: int = 0


@dataclass(frozen=True)
class Lease:
    deployment_id: str
    generation: int
    probe: bool
    override_epoch: int


class HealthStateStore(Protocol):
    async def snapshot(self, deployment_id: str) -> dict[str, Any]: ...
    async def acquire(
        self, deployment_id: str, maximum: int | None, *, force: bool = False
    ) -> Lease | None: ...
    async def release(self, lease: Lease, outcome: Outcome) -> None: ...
    async def override(self, deployment_id: str, action: str) -> dict[str, Any]: ...


class InMemoryHealthStore:
    def __init__(
        self, config: HealthConfig | None = None, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.config = config or HealthConfig()
        self.clock = clock
        self.states: dict[str, Health] = {}

    def _get(self, deployment_id: str) -> Health:
        if deployment_id not in self.states:
            self.states[deployment_id] = Health(
                changed_at=self.clock(), recent=deque(maxlen=self.config.window_size)
            )
        return self.states[deployment_id]

    def _transition(self, deployment_id: str, h: Health, state: State, reason: str) -> None:
        previous = h.state
        h.state, h.changed_at = state, self.clock()
        h.generation += 1
        h.successes = 0
        h.counters[f"{previous}->{state}"] += 1
        logging.getLogger("gateway").info(
            "circuit_transition",
            extra={
                "deployment_id": deployment_id,
                "from_state": previous,
                "to_state": state,
                "reason": reason,
            },
        )

    def _open(
        self, deployment_id: str, h: Health, reason: str, duration: float | None = None
    ) -> None:
        c = self.config
        if duration is None:
            h.trips = min(h.trips + 1, 32)
        h.until = self.clock() + (
            duration
            if duration is not None
            else min(c.max_cooldown_seconds, c.cooldown_seconds * 2 ** (h.trips - 1))
        )
        h.healthy_since = None
        self._transition(deployment_id, h, "OPEN", reason)

    async def snapshot(self, deployment_id: str) -> dict[str, Any]:
        h = self._get(deployment_id)
        failures = sum(not ok for ok in h.recent)
        return {
            "circuit_state": h.state,
            "in_flight": h.inflight,
            "probes": h.probes,
            "disabled": h.disabled,
            "time_until_next_state_change": max(0, h.until - self.clock()),
            "recent_successes": sum(h.recent),
            "recent_failures": failures,
            "failure_rate": failures / len(h.recent) if h.recent else 0,
            "latency_ewma_ms": h.latency_ewma,
            "consecutive_failures": h.consecutive_failures,
            "last_error_type": h.last_error,
            "last_state_change": h.changed_at,
            "transition_counters": dict(h.counters),
        }

    async def acquire(
        self, deployment_id: str, maximum: int | None, *, force: bool = False
    ) -> Lease | None:
        h, c = self._get(deployment_id), self.config
        if h.disabled or (maximum is not None and h.inflight >= maximum):
            return None
        if c.enabled and h.state == "OPEN":
            if h.until > self.clock() and not force:
                return None
            self._transition(deployment_id, h, "HALF_OPEN", "last_resort" if force else "cooldown")
        probe = c.enabled and h.state == "HALF_OPEN"
        if probe and h.probes >= c.probe_concurrency:
            return None
        if force:
            h.counters["last_resort"] += 1
            logging.getLogger("gateway").warning(
                "last_resort", extra={"deployment_id": deployment_id}
            )
        h.inflight += 1
        h.probes += int(probe)
        return Lease(deployment_id, h.generation, probe, h.override_epoch)

    async def release(self, lease: Lease, outcome: Outcome) -> None:
        h, c = self._get(lease.deployment_id), self.config
        h.inflight -= 1
        h.probes -= int(lease.probe)
        assert h.inflight >= 0 and h.probes >= 0
        h.counters["attempts"] += 1
        h.counters["chunks"] += outcome.chunks
        h.counters["bytes"] += outcome.bytes
        error = outcome.error
        if error in ("client_disconnected", "internal_error"):
            return
        if error is not None:
            h.last_error = error
            h.counters[error] += 1
        if error in ("provider_bad_request", "context_window_exceeded"):
            return
        special = error in (
            "provider_rate_limited",
            "provider_auth_error",
            "provider_quota_exceeded",
            "provider_billing_error",
            "provider_model_unavailable",
        )
        if not special:
            h.recent.append(error is None)
        # Stale ordinary attempts cannot retrip a new generation. A still-running probe
        # may fail after its peers closed the circuit; that failure must re-open it.
        # Manual overrides invalidate all earlier probes.
        late_probe = (
            lease.probe and h.state == "CLOSED" and lease.override_epoch == h.override_epoch
        )
        if lease.generation != h.generation and not late_probe:
            return
        if error is None:
            sample = outcome.ttft_ms if outcome.ttft_ms is not None else outcome.latency_ms
            h.latency_ewma = (
                sample
                if h.latency_ewma is None
                else (c.ewma_alpha * sample + (1 - c.ewma_alpha) * h.latency_ewma)
            )
            h.consecutive_failures = 0
            if h.healthy_since is None:
                h.healthy_since = self.clock()
            if self.clock() - h.healthy_since >= c.healthy_reset_seconds:
                h.trips = 0
            if h.state == "HALF_OPEN":
                h.successes += 1
                if h.successes >= c.probe_successes:
                    h.recent.clear()
                    self._transition(lease.deployment_id, h, "CLOSED", "probe_success")
            return
        h.healthy_since = None
        if not special:
            h.consecutive_failures += 1
        if not c.enabled:
            return
        if special:
            duration = (
                c.auth_cooldown_seconds
                if error
                in (
                    "provider_auth_error",
                    "provider_quota_exceeded",
                    "provider_billing_error",
                    "provider_model_unavailable",
                )
                else min(
                    c.rate_limit_max_seconds,
                    outcome.retry_after
                    if outcome.retry_after is not None
                    else c.rate_limit_seconds,
                )
            )
            if error == "provider_auth_error":
                logging.getLogger("gateway").error(
                    "provider_auth_error", extra={"deployment_id": lease.deployment_id}
                )
            self._open(lease.deployment_id, h, error, duration)
        elif (
            lease.probe
            or h.state == "HALF_OPEN"
            or h.consecutive_failures >= c.consecutive_failures
            or (
                len(h.recent) >= c.minimum_requests
                and sum(not ok for ok in h.recent) / len(h.recent) >= c.failure_rate
            )
        ):
            self._open(lease.deployment_id, h, error)

    async def override(self, deployment_id: str, action: str) -> dict[str, Any]:
        h = self._get(deployment_id)
        if action == "disable":
            h.override_epoch += 1
            h.disabled = True
            self._open(deployment_id, h, "manual_disable")
        elif action in ("enable", "reset-circuit"):
            h.override_epoch += 1
            h.disabled = False
            h.until = 0
            h.trips = h.consecutive_failures = 0
            h.healthy_since = None
            h.recent.clear()
            self._transition(deployment_id, h, "CLOSED", "manual_reset")
        else:
            raise ValueError("Unknown override")
        return await self.snapshot(deployment_id)
