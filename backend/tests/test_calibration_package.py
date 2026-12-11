import json
import sys
from pathlib import Path

import pytest

from scripts import package_calibration


@pytest.mark.parametrize("existing_failure", [False, True])
def test_packaging_cannot_silently_drop_the_conservative_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing_failure: bool
) -> None:
    selection = {
        "date": "fixture",
        "dataset_sha256": "dataset",
        "embedding_model": "fixture",
        "embedding_library_version": "fixture",
        "embedding_weights_sha256": "weights",
        "guard_version": "fixture",
        "guard_sha256": "guards",
        "candidate_threshold": 0.8,
        "accept_threshold": 0.82,
        "target": 0.01,
        "verifier_enabled": False,
        "verifier_selected": None,
    }
    reports = tmp_path / "eval/reports"
    reports.mkdir(parents=True)
    (reports / "calibration-dev.json").write_text(json.dumps(selection))
    output = tmp_path / "app/services/data/calibration.json"
    output.parent.mkdir(parents=True)
    if existing_failure:
        output.write_text(
            json.dumps(
                {**selection, "status": "synthetic_test_target_missed", "accept_threshold": 0.95}
            )
        )
    monkeypatch.setattr(
        package_calibration, "__file__", str(tmp_path / "scripts/package_calibration.py")
    )
    monkeypatch.setattr(
        sys, "argv", ["package"] + ([] if existing_failure else ["--conservative-fallback"])
    )
    package_calibration.main()
    result = json.loads(output.read_text())
    assert result["status"] == "synthetic_test_target_missed"
    assert result["accept_threshold"] == 0.95 and result["dev_accept_threshold"] == 0.82
    assert not result["verifier_enabled"]
