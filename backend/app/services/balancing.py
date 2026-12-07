"""Deployment ordering with explicit random sources and store snapshots."""

import random
from collections.abc import Mapping
from typing import Any, Protocol

from app.registry.models import Deployment, ModelEntry, ModelRegistry
from app.schemas.chat import ChatRequest
from app.services.health import HealthStateStore


class BalancingStrategy(Protocol):
    def order(
        self, deployments: list[Deployment], health: Mapping[str, dict[str, Any]]
    ) -> list[Deployment]: ...


class WeightedRoundRobin:
    def __init__(self) -> None:
        self.current: dict[str, int] = {}

    def order(
        self, deployments: list[Deployment], health: Mapping[str, dict[str, Any]]
    ) -> list[Deployment]:
        if not deployments:
            return []
        total = sum(d.weight for d in deployments)
        for d in deployments:
            self.current[d.id] = self.current.get(d.id, 0) + d.weight
        first = max(deployments, key=lambda d: self.current[d.id])
        self.current[first.id] -= total
        return [first, *(d for d in deployments if d != first)]


class WeightedRandom:
    def __init__(self, rng: random.Random) -> None:
        self.rng = rng

    def order(
        self, deployments: list[Deployment], health: Mapping[str, dict[str, Any]]
    ) -> list[Deployment]:
        remaining, result = deployments.copy(), []
        while remaining:
            selected = self.rng.choices(remaining, weights=[d.weight for d in remaining])[0]
            result.append(selected)
            remaining.remove(selected)
        return result


class LeastInflight:
    def __init__(self, rng: random.Random) -> None:
        self.rng = rng

    def order(
        self, deployments: list[Deployment], health: Mapping[str, dict[str, Any]]
    ) -> list[Deployment]:
        remaining, result = deployments.copy(), []
        while remaining:
            pair = self.rng.sample(remaining, min(2, len(remaining)))
            first = min(pair, key=lambda d: health[d.id]["in_flight"] / d.weight)
            result.append(first)
            remaining.remove(first)
        return result


class LatencyEWMA:
    def __init__(self, rng: random.Random, exploration: float = 0.05) -> None:
        self.rng, self.exploration = rng, exploration

    def order(
        self, deployments: list[Deployment], health: Mapping[str, dict[str, Any]]
    ) -> list[Deployment]:
        # Cold deployments get a first sample; exploration periodically revisits slower routes.
        shuffled = self.rng.sample(deployments, len(deployments))
        result = sorted(
            shuffled,
            key=lambda d: (
                health[d.id]["latency_ewma_ms"]
                if health[d.id]["latency_ewma_ms"] is not None
                else -1
            ),
        )
        if result and self.rng.random() < self.exploration:
            first = self.rng.choice(result)
            result.remove(first)
            result.insert(0, first)
        return result


class BalancedSelector:
    def __init__(
        self,
        registry: ModelRegistry,
        store: HealthStateStore,
        available: set[str],
        *,
        rng: random.Random | None = None,
        exploration: float = 0.05,
        breaker_enabled: bool = True,
        probe_concurrency: int = 1,
    ) -> None:
        self.registry, self.store, self.available = registry, store, available
        rng = rng or random.Random()
        self.breaker_enabled = breaker_enabled
        self.probe_concurrency = probe_concurrency
        self.strategies: dict[str, BalancingStrategy] = {
            "weighted_round_robin": WeightedRoundRobin(),
            "weighted_random": WeightedRandom(rng),
            "least_inflight": LeastInflight(rng),
            "latency_ewma": LatencyEWMA(rng, exploration),
        }

    async def select(self, request: ChatRequest, primary: ModelEntry) -> list[ModelEntry]:
        result: list[ModelEntry] = []

        for model in self.registry.chain(primary):
            routes = model.routes()
            snapshots = {d.id: await self.store.snapshot(d.id) for d in routes}
            eligible = []
            excluded: list[ModelEntry] = []
            for d in routes:
                h = snapshots[d.id]
                if (
                    not model.enabled
                    or not d.enabled
                    or d.id not in self.available
                    or h["disabled"]
                ):
                    continue
                blocked = d.max_concurrency is not None and h["in_flight"] >= d.max_concurrency
                blocked |= (
                    self.breaker_enabled
                    and h["circuit_state"] == "OPEN"
                    and h["time_until_next_state_change"] > 0
                )
                blocked |= (
                    self.breaker_enabled
                    and h["circuit_state"] == "HALF_OPEN"
                    and h["probes"] >= self.probe_concurrency
                )
                if blocked:
                    excluded.append(model.target(d))
                else:
                    eligible.append(d)
            result.extend(
                model.target(d) for d in self.strategies[model.balancing].order(eligible, snapshots)
            )
            result.extend(excluded)
        return result
