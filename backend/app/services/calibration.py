"""Packaged calibration metadata shared by defaults, startup and the admin API."""

import json
import logging
from pathlib import Path
from typing import Any

PATH = Path(__file__).with_name("data") / "calibration.json"
CALIBRATION: dict[str, Any] = (
    json.loads(PATH.read_text(encoding="utf-8"))
    if PATH.exists()
    else {
        "status": "uncalibrated",
        "accept_threshold": 1.0,
        "candidate_threshold": 0.8,
        "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
        "guard_version": "english-v1",
    }
)


def warn_mismatch(model: str, guard_version: str) -> None:
    if model != CALIBRATION["embedding_model"] or guard_version != CALIBRATION["guard_version"]:
        logging.getLogger("gateway").warning(
            "semantic_calibration_mismatch",
            extra={
                "reason": f"configured model={model}, guard={guard_version}; "
                f"calibrated model={CALIBRATION['embedding_model']}, "
                f"guard={CALIBRATION['guard_version']}"
            },
        )
