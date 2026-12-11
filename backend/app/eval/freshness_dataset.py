"""Tuning loader deliberately cannot expose held-out predictions."""

import json
from pathlib import Path
from typing import Any, Literal

DATASET = Path(__file__).resolve().parents[2] / "eval" / "freshness_prompts.jsonl"


def load(split: Literal["train", "dev"], path: Path = DATASET) -> list[dict[str, Any]]:
    if split not in ("train", "dev"):
        raise ValueError("Held-out test split is reserved for final evaluation")
    return [
        row
        for line in path.read_text(encoding="utf-8").splitlines()
        if (row := json.loads(line))["split"] == split
    ]
