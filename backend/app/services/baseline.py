"""Notional baseline pricing using the request's effective model access."""

from decimal import Decimal

from app.registry.models import ModelRegistry
from app.services.cost import calculate_cost

BASELINE_TIERS = {"small": 0, "medium": 1, "powerful": 2}


class BaselinePricing:
    def __init__(self, registry: ModelRegistry) -> None:
        self.models = sorted(
            (model for model in registry.models if model.enabled),
            key=lambda model: (-BASELINE_TIERS[model.tier], model.name),
        )

    def cost(self, allowed: tuple[str, ...] | None, prompt: int, completion: int) -> Decimal | None:
        for model in self.models:
            if allowed is None or model.name in allowed:
                return calculate_cost(
                    prompt, completion, model.input_price_per_1m, model.output_price_per_1m
                )
        return None
