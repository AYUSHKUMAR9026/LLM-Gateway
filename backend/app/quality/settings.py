"""Validated tenant controls, shared by administration and cache identity."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class QualitySettings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    cascade_mode: Literal["off", "shadow", "on"] = "off"
    cascade_max_escalations: int = Field(default=1, ge=0, le=2)
    on_uncertain: Literal["accept", "escalate", "judge"] = "accept"
    judge_mode: Literal["off", "uncertain", "sampled"] = "off"
    judge_sample_rate: float = Field(default=0.01, ge=0, le=1)
    judge_model: str | None = Field(default=None, min_length=1, max_length=200)
    judge_max_per_minute: int = Field(default=2, ge=0, le=1000)
    judge_timeout: float = Field(default=10, gt=0, le=60)
    quality_sampling_rate: float = Field(default=1, ge=0, le=1)
    cascade_adaptive_bypass: bool = False

    @model_validator(mode="after")
    def requires_model(self) -> "QualitySettings":
        if self.judge_mode != "off" and not self.judge_model:
            raise ValueError("Enabled judge requires an allowed model alias")
        return self
