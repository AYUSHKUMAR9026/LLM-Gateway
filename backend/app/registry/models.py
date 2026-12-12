import logging
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class MockScript(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    latency_ms: float = Field(default=0, ge=0)
    random_latency_ms: float = Field(default=0, ge=0)
    failure_probability: float = Field(default=0, ge=0, le=1)
    seed: int = 0
    healthy_requests: int | None = Field(default=None, ge=0)
    unavailable_seconds: float = Field(default=0, ge=0)
    retry_after: float | None = Field(default=None, ge=0)
    outputs: list[str] | None = Field(default=None, min_length=1, max_length=1000)
    finish_reason: Literal["stop", "length", "tool_calls", "content_filter", "function_call"] = (
        "stop"
    )


class Deployment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    provider: Literal["openai", "groq", "gemini", "mock"]
    upstream_model: str = Field(min_length=1)
    api_key_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    base_url: str | None = Field(default=None, pattern=r"^https?://[^\s]+$")
    weight: int = Field(default=1, gt=0)
    enabled: bool = True
    max_concurrency: int | None = Field(default=None, gt=0)
    label: str | None = None
    input_price_per_million: Decimal | None = Field(
        default=None, ge=0, allow_inf_nan=False, max_digits=24, decimal_places=12
    )
    output_price_per_million: Decimal | None = Field(
        default=None, ge=0, allow_inf_nan=False, max_digits=24, decimal_places=12
    )
    mock: MockScript | None = None

    @model_validator(mode="after")
    def credentials(self) -> "Deployment":
        if self.provider != "mock" and self.api_key_env is None:
            raise ValueError("Real deployments require api_key_env")
        if self.mock is not None and self.provider != "mock":
            raise ValueError("Mock scripts require the mock provider")
        return self


class ModelEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    name: str = Field(min_length=1, pattern=r"^[^/\s]+$")
    provider: Literal["openai", "groq", "gemini", "mock"] = "mock"
    upstream_model: str = Field(default="echo", min_length=1)
    input_price_per_1m: Decimal = Field(ge=0, allow_inf_nan=False, max_digits=24, decimal_places=12)
    output_price_per_1m: Decimal = Field(
        ge=0, allow_inf_nan=False, max_digits=24, decimal_places=12
    )
    tier: Literal["small", "medium", "powerful"]
    supports_tools: bool = False
    supports_json_mode: bool = False
    route_priority: int = Field(default=0, ge=0)
    routing: bool = True
    context_window: int = Field(gt=0)
    enabled: bool
    cache: bool = True
    cache_version: str = Field(default="1", min_length=1, max_length=128)
    cache_ttl_seconds: int | None = Field(default=None, ge=1, le=31536000)
    fallbacks: list[str] = Field(default_factory=list)
    deployments: list[Deployment] | None = Field(default=None, min_length=1)
    balancing: Literal[
        "weighted_round_robin", "weighted_random", "least_inflight", "latency_ewma"
    ] = "least_inflight"
    # Execution targets are immutable model snapshots with deployment prices applied.
    deployment_id: str | None = Field(default=None, exclude=True)

    @model_validator(mode="before")
    @classmethod
    def legacy_fields(cls, value: Any) -> Any:
        if isinstance(value, dict) and value.get("deployments") is None:
            if "provider" not in value or "upstream_model" not in value:
                raise ValueError("Legacy entries require provider and upstream_model")
        return value

    def routes(self) -> list[Deployment]:
        return self.deployments or [
            Deployment.model_construct(
                id=self.name, provider=self.provider, upstream_model=self.upstream_model
            )
        ]

    def target(self, deployment: Deployment) -> "ModelEntry":
        return self.model_copy(
            update={
                "deployment_id": deployment.id,
                "provider": deployment.provider,
                "upstream_model": deployment.upstream_model,
                "enabled": self.enabled and deployment.enabled,
                "input_price_per_1m": deployment.input_price_per_million
                if deployment.input_price_per_million is not None
                else self.input_price_per_1m,
                "output_price_per_1m": deployment.output_price_per_million
                if deployment.output_price_per_million is not None
                else self.output_price_per_1m,
            }
        )


class ModelRegistry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_chain_length: int = Field(default=4, ge=1)
    models: list[ModelEntry] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_names(self) -> "ModelRegistry":
        aliases = [model.name for model in self.models]
        if "auto" in aliases:
            raise ValueError("auto is reserved for intelligent routing")
        qualified = [
            f"{model.provider}/{model.upstream_model}"
            for model in self.models
            if model.deployments is None
        ]
        if len(set(aliases)) != len(aliases) or len(set(qualified)) != len(qualified):
            raise ValueError("Duplicate model alias or provider/upstream model")
        ids = [d.id for m in self.models for d in m.routes()]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate deployment id")
        if any(m.enabled and not any(d.enabled for d in m.routes()) for m in self.models):
            raise ValueError("Enabled models require an enabled deployment")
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
            if model.enabled and (
                name == model.name
                or any(name == f"{d.provider}/{d.upstream_model}" for d in model.routes())
            ):
                return model
        raise KeyError(name)
