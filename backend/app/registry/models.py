import logging
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str = Field(min_length=1, pattern=r"^[^/\s]+$")
    provider: Literal["openai", "groq", "gemini", "mock"]
    upstream_model: str = Field(min_length=1)
    input_price_per_1m: Decimal = Field(ge=0, allow_inf_nan=False, max_digits=24, decimal_places=12)
    output_price_per_1m: Decimal = Field(
        ge=0, allow_inf_nan=False, max_digits=24, decimal_places=12
    )
    tier: Literal["small", "medium", "powerful"]
    context_window: int = Field(gt=0)
    enabled: bool
    fallbacks: list[str] = Field(default_factory=list)


class ModelRegistry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_chain_length: int = Field(default=4, ge=1)
    models: list[ModelEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_names(self) -> "ModelRegistry":
        aliases = [model.name for model in self.models]
        qualified = [f"{model.provider}/{model.upstream_model}" for model in self.models]
        if len(set(aliases)) != len(aliases) or len(set(qualified)) != len(qualified):
            raise ValueError("Duplicate model alias or provider/upstream model")
        by_name = {m.name: m for m in self.models}
        tiers = {"small": 0, "medium": 1, "powerful": 2}
        for primary in self.models:
            seen: set[str] = set()

            def visit(
                model: ModelEntry,
                path: tuple[str, ...],
                seen: set[str] = seen,
                primary: ModelEntry = primary,
            ) -> None:
                if model.name in path:
                    raise ValueError("Fallback cycle or self-reference")
                seen.add(model.name)
                for name in model.fallbacks:
                    target = by_name.get(name)
                    if target is None or not target.enabled:
                        raise ValueError("Fallback must reference an existing enabled model")
                    if tiers[target.tier] < tiers[primary.tier]:
                        logging.getLogger("gateway").warning("fallback_lower_capability")
                    visit(target, (*path, model.name))

            visit(primary, ())
            if len(seen) > self.max_chain_length:
                raise ValueError("Fallback chain exceeds maximum length")
        return self

    def chain(self, primary: ModelEntry) -> list[ModelEntry]:
        result: list[ModelEntry] = []

        def visit(model: ModelEntry) -> None:
            if model in result:
                return
            result.append(model)
            for name in model.fallbacks:
                visit(self.resolve(name))

        visit(primary)
        return result

    @classmethod
    def load(cls, path: Path, max_chain_length: int = 4) -> "ModelRegistry":
        with path.open(encoding="utf-8") as source:
            # Read scalars as strings so registry prices never pass through binary floats.
            data = yaml.load(source, Loader=yaml.BaseLoader)
            data["max_chain_length"] = max_chain_length
            return cls.model_validate(data)

    def resolve(self, name: str) -> ModelEntry:
        for model in self.models:
            if model.enabled and name in (model.name, f"{model.provider}/{model.upstream_model}"):
                return model
        raise KeyError(name)
