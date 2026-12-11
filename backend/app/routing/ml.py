"""Sparse logistic sufficiency classifiers; standard library inference only."""

import math
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.routing.features import CONFIG, Features, Policy, Tier, feature_signature, sparse_features


def sigmoid(value: float) -> float:
    if value >= 0:
        return 1 / (1 + math.exp(-value))
    exp = math.exp(value)
    return exp / (1 + exp)


class LinearModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    weights: dict[int, float]
    intercept: float
    calibration_slope: float = 1
    calibration_intercept: float = 0


class MLArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    router_version: str
    feature_version: str
    feature_signature: str
    hashing_dimension: int
    tiers: list[Tier]
    models: dict[Tier, LinearModel]
    thresholds: dict[Policy, float]
    dataset_hash: str
    trained_at: str
    provenance: str
    dev_metrics: dict[str, float] = Field(default_factory=dict)
    test_metrics: dict[str, float] = Field(default_factory=dict)

    @classmethod
    def load(cls, path: Path, tiers: set[str]) -> "MLArtifact":
        artifact = cls.model_validate_json(path.read_text(encoding="utf-8"))
        if (
            artifact.feature_version != CONFIG.feature_version
            or artifact.feature_signature != feature_signature()
            or artifact.hashing_dimension != CONFIG.hashing_dimension
            or set(artifact.tiers) != tiers
            or set(artifact.models) != tiers
            or set(artifact.thresholds) != set(CONFIG.thresholds)
        ):
            raise ValueError("Incompatible routing artifact")
        if any(not 0 <= t <= 1 for t in artifact.thresholds.values()):
            raise ValueError("Invalid policy probability")
        return artifact

    def predict(self, features: Features) -> dict[Tier, float]:
        sparse = sparse_features(features)
        return {
            tier: sigmoid(
                model.calibration_slope
                * (
                    model.intercept
                    + sum(model.weights.get(i, 0) * value for i, value in sparse.items())
                )
                + model.calibration_intercept
            )
            for tier, model in self.models.items()
        }
