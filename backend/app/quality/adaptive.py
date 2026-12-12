"""Opt-in process-local escalation EWMA; bounded tenant/task/tier keys."""

import time
from collections import Counter
from collections.abc import Callable

from app.routing.router import RouteDecision


def reason_class(route: RouteDecision) -> str:
    return next((r for r in route.reason_codes if r.startswith("task_")), "other")


class AdaptiveBypass:
    def __init__(
        self,
        *,
        minimum: int = 20,
        threshold: float = 0.8,
        cooldown: float = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.minimum, self.threshold, self.cooldown, self.clock = (
            minimum,
            threshold,
            cooldown,
            clock,
        )
        self.state: dict[tuple[str, str, str], tuple[int, float, float]] = {}
        self.counters: Counter[str] = Counter()

    def observe(self, tenant: str, route: RouteDecision, rejected: bool) -> None:
        key = tenant, reason_class(route), route.routed_tier
        count, rate, until = self.state.get(key, (0, 0.0, 0.0))
        rate = float(rejected) if count == 0 else 0.2 * rejected + 0.8 * rate
        count += 1
        if count >= self.minimum and rate > self.threshold:
            until = self.clock() + self.cooldown
            self.counters["activated"] += 1
        if key not in self.state and len(self.state) >= 4096:
            self.state.pop(next(iter(self.state)))
        self.state[key] = count, rate, until

    def active(self, tenant: str, route: RouteDecision) -> bool:
        active = (
            self.state.get((tenant, reason_class(route), route.routed_tier), (0, 0.0, 0.0))[2]
            > self.clock()
        )
        if active:
            self.counters["bypassed"] += 1
        return active
