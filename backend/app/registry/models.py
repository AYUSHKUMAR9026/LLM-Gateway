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


class ModelRegistry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    models: list[ModelEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_names(self) -> "ModelRegistry":
        aliases = [model.name for model in self.models]
        qualified = [f"{model.provider}/{model.upstream_model}" for model in self.models]
        if len(set(aliases)) != len(aliases) or len(set(qualified)) != len(qualified):
            raise ValueError("Duplicate model alias or provider/upstream model")
        return self

    @classmethod
    def load(cls, path: Path) -> "ModelRegistry":
        with path.open(encoding="utf-8") as source:
            # Read scalars as strings so registry prices never pass through binary floats.
            return cls.model_validate(yaml.load(source, Loader=yaml.BaseLoader))

    def resolve(self, name: str) -> ModelEntry:
        for model in self.models:
            if model.enabled and name in (model.name, f"{model.provider}/{model.upstream_model}"):
                return model
        raise KeyError(name)
