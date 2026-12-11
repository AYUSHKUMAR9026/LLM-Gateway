"""Offline sklearn training. TEST is never used for fitting or operating points."""

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from app.eval.collect_routing_data import read_jsonl
from app.eval.routing_dataset import Prompt, dataset_hash, labels, load, subset
from app.eval.routing_metrics import metrics, observations
from app.routing.features import (
    CONFIG,
    TIERS,
    Policy,
    Tier,
    extract,
    feature_signature,
    sparse_features,
)
from app.routing.ml import LinearModel, MLArtifact
from app.schemas.chat import ChatRequest


def vectors(records: list[Prompt]) -> list[dict[int, float]]:
    return [
        sparse_features(
            extract(
                ChatRequest(
                    model="auto", messages=r.messages, max_tokens=r.metadata.get("max_tokens", 256)
                )
            )
        )
        for r in records
    ]


def fit(
    train: list[Prompt],
    dev: list[Prompt],
    rows: list[dict[str, Any]],
    tiers: list[Tier],
    retention: float = 0.98,
) -> MLArtifact:
    # Imports are strictly offline. Default runtime/CI has no numpy/sklearn dependency.
    import numpy as np
    from scipy.sparse import csr_matrix
    from sklearn.linear_model import LogisticRegression

    selected_labels = labels(train + dev, rows, list(tiers))
    train = [r for r in train if r.id in selected_labels]
    dev = [r for r in dev if r.id in selected_labels]
    if not train or not dev:
        raise ValueError("Need complete train and dev outputs for every configured tier")
    dimensions = CONFIG.hashing_dimension + len(
        extract(ChatRequest(model="auto", messages=train[0].messages)).engineered
    )

    def matrix(records: list[Prompt]) -> Any:
        sparse = vectors(records)
        return csr_matrix(
            (
                [value for row in sparse for value in row.values()],
                (
                    [i for i, row in enumerate(sparse) for _ in row],
                    [key for row in sparse for key in row],
                ),
            ),
            shape=(len(records), dimensions),
        )

    train_x, dev_x = matrix(train), matrix(dev)
    models: dict[Tier, LinearModel] = {}
    for tier in tiers:
        y = np.array(
            [
                int(tiers.index(cast(Tier, selected_labels[r.id])) <= tiers.index(tier))
                for r in train
            ]
        )
        if len(set(y)) == 1:
            models[tier] = LinearModel(weights={}, intercept=36 if y[0] else -36)
            continue
        classifier = LogisticRegression(C=1, max_iter=1000, random_state=42).fit(train_x, y)
        dev_y = np.array(
            [int(tiers.index(cast(Tier, selected_labels[r.id])) <= tiers.index(tier)) for r in dev]
        )
        slope, intercept = 1.0, 0.0
        if len(set(dev_y)) > 1:
            calibrator = LogisticRegression(C=1, max_iter=1000, random_state=42).fit(
                classifier.decision_function(dev_x).reshape(-1, 1), dev_y
            )
            slope, intercept = float(calibrator.coef_[0][0]), float(calibrator.intercept_[0])
        models[tier] = LinearModel(
            weights={i: float(value) for i, value in enumerate(classifier.coef_[0]) if value},
            intercept=float(classifier.intercept_[0]),
            calibration_slope=slope,
            calibration_intercept=intercept,
        )
    artifact = MLArtifact(
        router_version="ml-v2",
        feature_version=CONFIG.feature_version,
        feature_signature=feature_signature(),
        hashing_dimension=CONFIG.hashing_dimension,
        tiers=tiers,
        models=models,
        thresholds=dict(CONFIG.ml_thresholds),
        dataset_hash=dataset_hash(train + dev),
        trained_at=datetime.now(UTC).isoformat(),
        provenance="offline outputs; train fit and dev calibration/operating points; "
        "no test tuning",
    )
    grid = observations(dev, rows, list(tiers))
    probabilities = {
        r.id: artifact.predict(
            extract(
                ChatRequest(
                    model="auto", messages=r.messages, max_tokens=r.metadata.get("max_tokens", 256)
                )
            )
        )
        for r in dev
    }
    candidates: list[tuple[float, dict[str, Any]]] = []
    for threshold in (0.5, 0.7, 0.8, 0.9, 0.95, 0.98, 0.99, 0.995, 0.999, 1.0):
        choices = {
            identity: next((t for t in tiers if values[t] >= threshold), tiers[-1])
            for identity, values in probabilities.items()
        }
        result = metrics(grid, choices, list(tiers))
        if result["relative_pass_rate"] is not None and result["relative_pass_rate"] >= retention:
            candidates.append((threshold, result))
    for policy, minimum in (
        ("cost", retention),
        ("balanced", max(retention, 0.99)),
        ("quality", 1.0),
    ):
        viable = [(t, m) for t, m in candidates if m["relative_pass_rate"] >= minimum]
        # Zero-priced tiers cannot establish savings; conservative tie picks higher cutoff.
        threshold, result = (
            min(viable, key=lambda pair: (pair[1]["notional_cost"], -pair[0]))
            if viable
            else (1.0, {})
        )
        artifact.thresholds[cast(Policy, policy)] = threshold
        artifact.dev_metrics[policy + "_relative_pass_rate"] = float(
            result.get("relative_pass_rate", 0)
        )
        artifact.dev_metrics[policy + "_relative_cost"] = float(result.get("relative_cost") or 0)
    return artifact


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tiers", default="small,medium,powerful")
    parser.add_argument("--retention", type=float, default=0.98)
    args = parser.parse_args()
    tiers = [cast(Tier, t) for t in args.tiers.split(",")]
    if not tiers or tiers != [t for t in TIERS if t in tiers] or not 0 < args.retention <= 1:
        parser.error("Use ordered unique configured tiers and retention in (0,1]")
    records = load(args.corpus)
    # Raw rows are filtered before label creation; test outputs never affect training hash.
    train, dev = subset(records, "train", training=True), subset(records, "dev", training=True)
    ids = {r.id for r in train + dev}
    rows = [row for row in read_jsonl(args.results) if row["prompt_id"] in ids]
    artifact = fit(train, dev, rows, tiers, args.retention)
    payload = artifact.model_dump()
    payload["dataset_hash"] = hashlib.sha256(
        (dataset_hash(train + dev) + json.dumps(rows, sort_keys=True)).encode()
    ).hexdigest()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "dev_metrics": artifact.dev_metrics,
                "operating_points": artifact.thresholds,
                "test": "PENDING, not evaluated",
            }
        )
    )


if __name__ == "__main__":
    main()
