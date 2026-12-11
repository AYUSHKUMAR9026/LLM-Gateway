"""Notional cost and verifier metrics for completely observed prompt/tier grids."""

import math
import random
from collections.abc import Mapping
from typing import Any

from app.eval.routing_dataset import Prompt
from app.eval.verifiers import verify


def wilson(successes: int, n: int) -> list[float]:
    if not n:
        return [0, 1]
    z = 1.959963984540054
    p = successes / n
    center = (p + z * z / (2 * n)) / (1 + z * z / n)
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return [max(0, center - margin), min(1, center + margin)]


def observations(
    records: list[Prompt], rows: list[dict[str, Any]], tiers: list[str]
) -> dict[str, dict[str, dict[str, Any]]]:
    by_id = {r.id: r for r in records}
    grid: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        identity, tier = row["prompt_id"], row["tier"]
        if (
            identity in by_id
            and tier in tiers
            and row.get("http_status") == 200
            and row.get("resolved_tier", tier) == tier
        ):
            grid.setdefault(identity, {})[tier] = {
                "pass": verify(row["text"], by_id[identity].verifier).passed,
                "cost": float(row["notional_cost"]),
            }
    return {key: value for key, value in grid.items() if all(t in value for t in tiers)}


def metrics(
    grid: dict[str, dict[str, dict[str, Any]]], choices: Mapping[str, str], tiers: list[str]
) -> dict[str, Any]:
    identities = sorted(set(grid) & set(choices))
    n = len(identities)
    if not n:
        raise ValueError("No complete labeled observations in split")
    passes = baseline_pass = under = over = 0
    cost = baseline_cost = 0.0
    distribution = dict.fromkeys(tiers, 0)
    paired = []
    for identity in identities:
        row, chosen = grid[identity], choices[identity]
        oracle = next((t for t in tiers if row[t]["pass"]), tiers[-1])
        passed, base = int(row[chosen]["pass"]), int(row[tiers[-1]]["pass"])
        passes += passed
        baseline_pass += base
        cost += row[chosen]["cost"]
        baseline_cost += row[tiers[-1]]["cost"]
        distribution[chosen] += 1
        under += int(not passed and any(row[t]["pass"] for t in tiers[tiers.index(chosen) + 1 :]))
        over += int(tiers.index(chosen) > tiers.index(oracle))
        paired.append((passed, base))
    rng = random.Random(42)
    ratios = []
    for _ in range(500):
        sample = rng.choices(paired, k=n)
        denominator = sum(v[1] for v in sample)
        if denominator:
            ratios.append(sum(v[0] for v in sample) / denominator)
    ratios.sort()
    return {
        "n": n,
        "passes": passes,
        "pass_rate": passes / n,
        "pass_rate_ci95": wilson(passes, n),
        "relative_pass_rate": passes / baseline_pass if baseline_pass else None,
        "relative_pass_bootstrap_ci95": [
            ratios[int(len(ratios) * 0.025)],
            ratios[min(len(ratios) - 1, int(len(ratios) * 0.975))],
        ]
        if ratios
        else None,
        "notional_cost": cost,
        "relative_cost": cost / baseline_cost if baseline_cost else None,
        "tier_distribution": distribution,
        "under_routing_rate": under / n,
        "over_routing_rate": over / n,
    }
