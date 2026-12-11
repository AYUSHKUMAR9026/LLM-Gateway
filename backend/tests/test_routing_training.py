"""Optional eval-group tests; runtime CI does not install scientific libraries."""

from pathlib import Path

import pytest
from test_routing import chat, context, registry
from test_routing_eval import fixture_rows

from app.eval.build_routing_corpus import build
from app.eval.evaluate_routing import evaluate
from app.eval.routing_dataset import subset
from app.eval.train_router import fit, vectors
from app.routing.features import TIERS, extract
from app.routing.ml import LinearModel, MLArtifact


def test_sklearn_parity_and_calibration(tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    sklearn = pytest.importorskip("sklearn.linear_model")
    records = build()[:80]
    sparse = vectors(records)
    dimensions = max(max(row) for row in sparse) + 1
    x = np.zeros((len(records), dimensions))
    for i, row in enumerate(sparse):
        for key, value in row.items():
            x[i, key] = value
    y = np.array([r.difficulty > 2 for r in records])
    trained = sklearn.LogisticRegression(random_state=42).fit(x, y)
    calibrated = sklearn.LogisticRegression(random_state=42).fit(
        trained.decision_function(x).reshape(-1, 1), y
    )
    exported = LinearModel(
        weights=dict(enumerate(trained.coef_[0].tolist())),
        intercept=float(trained.intercept_[0]),
        calibration_slope=float(calibrated.coef_[0][0]),
        calibration_intercept=float(calibrated.intercept_[0]),
    )
    from test_routing_eval import artifact

    model = artifact().model_copy(update={"models": {"small": exported}})
    for i, record in enumerate(records):
        probability = model.predict(extract(chat(record.messages[0].text, max_tokens=256)))["small"]
        # Parity includes the dev-style logistic calibration transform.
        baseline = calibrated.predict_proba(trained.decision_function(x[i : i + 1]).reshape(-1, 1))[
            0, 1
        ]
        assert abs(probability - baseline) <= 1e-6


def test_fit_determinism_evaluation_loco_and_test_isolation(tmp_path: Path) -> None:
    pytest.importorskip("sklearn")
    records = build()
    rows = fixture_rows(records)
    train = subset(records, "train", training=True)
    dev = subset(records, "dev", training=True)
    a = fit(train, dev, rows, list(TIERS))
    b = fit(train, dev, rows, list(TIERS))
    assert a.model_dump(exclude={"trained_at"}) == b.model_dump(exclude={"trained_at"})
    test_ids = {r.id for r in subset(records, "test")}
    poisoned = [{**row, "text": "poison"} if row["prompt_id"] in test_ids else row for row in rows]
    c = fit(train, dev, poisoned, list(TIERS))
    assert a.model_dump(exclude={"trained_at"}) == c.model_dump(exclude={"trained_at"})
    for category in ("logic", "snippet"):
        left_train = subset(records, "train", training=True, leave_out=category)
        left_dev = subset(records, "dev", training=True, leave_out=category)
        left = fit(left_train, left_dev, rows, list(TIERS))
        held = [r for r in dev if r.category == category]
        assert evaluate(held, rows, left, registry(), context(), sweep=False)["n"] == 16
    result = evaluate(dev, rows, a, registry(), context())
    assert result["n"] == 128
    assert result["metrics"]["oracle"]["pass_rate"] == 1
    assert result["metrics"]["always_powerful"]["relative_cost"] == 1
    assert "ml_balanced" in result["metrics"]
    path = tmp_path / "artifact.json"
    path.write_text(a.model_dump_json())
    assert MLArtifact.load(path, set(TIERS)).dataset_hash == a.dataset_hash
    with pytest.raises(ValueError, match="complete train and dev"):
        fit([], [], rows, list(TIERS))
    failed = [{**row, "text": "wrong"} for row in rows]
    conservative = fit(train, dev, failed, list(TIERS))
    assert set(conservative.thresholds.values()) == {1.0}
