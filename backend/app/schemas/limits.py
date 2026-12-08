from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RateLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)
    rpm_limit: int | None = Field(default=None, ge=0, le=1_000_000_000)
    tpm_limit: int | None = Field(default=None, ge=0, le=1_000_000_000)


class BudgetSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)
    monthly_budget: Decimal | None = Field(
        default=None, ge=0, max_digits=18, decimal_places=8, allow_inf_nan=False
    )
    enforcement: Literal["soft", "hard"] = "soft"
    warn_thresholds: list[int] = Field(default_factory=lambda: [80, 95])

    @field_validator("warn_thresholds")
    @classmethod
    def thresholds(cls, values: list[int]) -> list[int]:
        if any(value < 1 or value > 100 for value in values):
            raise ValueError("Thresholds must be between 1 and 100")
        return sorted(set(values))
