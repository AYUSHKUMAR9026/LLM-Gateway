"""Explicit split access; tuning entry points cannot request held-out records."""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict


class Pair(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    group_id: str
    text_a: str
    text_b: str
    should_hit: bool
    category: str
    split: Literal["train", "dev", "test"]


def load_tuning(path: Path, split: Literal["train", "dev"]) -> list[Pair]:
    if split not in ("train", "dev"):
        raise ValueError("Calibration cannot read held-out test records")
    return [
        Pair.model_validate(row)
        for line in path.read_text(encoding="utf-8").splitlines()
        if (row := json.loads(line))["split"] == split
    ]
