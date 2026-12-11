"""Package the frozen dev metadata. Never reads held-out predictions."""

import argparse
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
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--conservative-fallback",
        action="store_true",
        help="Keep the predeclared 0.95 runtime default when held-out qualification fails",
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    selected = json.loads((root / "eval/reports/calibration-dev.json").read_text())
    metadata = {key: selected[key] for key in FIELDS}
    output = root / "app/services/data/calibration.json"
    previous = json.loads(output.read_text()) if output.exists() else {}
    preserve_fallback = previous.get("status") == "synthetic_test_target_missed" and all(
        previous.get(key) == metadata[key]
        for key in ("dataset_sha256", "guard_sha256", "embedding_weights_sha256")
    )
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
    if args.conservative_fallback or preserve_fallback:
        metadata.update(
            {
                "status": "synthetic_test_target_missed",
                "dev_accept_threshold": metadata["accept_threshold"],
                "accept_threshold": metadata["conservative_fallback_threshold"],
                "fallback_reason": "Held-out hard-negative false-hit rate exceeded "
                f"{100 * metadata['target']:g}%; "
                "runtime retains the predeclared conservative threshold, without test tuning",
            }
        )
    output.write_text(json.dumps(metadata, indent=2) + "\n", newline="\n")


if __name__ == "__main__":
    main()
