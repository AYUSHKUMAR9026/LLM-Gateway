"""Package the frozen dev metadata. Never reads held-out predictions."""

import json
from pathlib import Path

FIELDS = (
    "date",
    "dataset_sha256",
    "embedding_model",
    "embedding_library_version",
    "embedding_weights_sha256",
    "guard_version",
    "guard_sha256",
    "candidate_threshold",
    "accept_threshold",
    "target",
    "verifier_enabled",
    "verifier_selected",
)


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    selected = json.loads((root / "eval/reports/calibration-dev.json").read_text())
    metadata = {key: selected[key] for key in FIELDS}
    metadata.update(
        {
            "status": "synthetic_dev_calibrated",
            "guard_profile": "strict",
            "guard_overlap": 0.15,
            "guard_pipeline_version": "1",
            "report": "backend/eval/reports/calibration-dev.json",
            "conservative_fallback_threshold": 0.95,
        }
    )
    (root / "app/services/data/calibration.json").write_text(
        json.dumps(metadata, indent=2) + "\n", newline="\n"
    )


if __name__ == "__main__":
    main()
