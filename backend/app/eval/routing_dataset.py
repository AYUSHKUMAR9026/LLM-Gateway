"""File-only datasets, grouped splitting and protected training access."""

import hashlib
import random
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.chat import Message

Split = Literal["train", "dev", "test"]


class Prompt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    group_id: str
    category: str
    difficulty: int = Field(ge=1, le=5)
    messages: list[Message] = Field(min_length=1)
    verifier: dict[str, Any]
    metadata: dict[str, Any] = Field(default_factory=dict)


def load(path: Path) -> list[Prompt]:
    records = [
        Prompt.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    if len({r.id for r in records}) != len(records):
        raise ValueError("Duplicate prompt IDs")
    categories: dict[str, str] = {}
    for record in records:
        prior = categories.setdefault(record.group_id, record.category)
        if prior != record.category:
            raise ValueError("A group cannot span categories")
    return records


def split_groups(records: list[Prompt], seed: int = 42) -> dict[str, Split]:
    result: dict[str, Split] = {}
    for category in sorted({r.category for r in records}):
        groups = sorted({r.group_id for r in records if r.category == category})
        random.Random(f"{seed}:{category}").shuffle(groups)
        for i, group in enumerate(groups):
            result[group] = (
                "train" if i < len(groups) * 0.5 else "dev" if i < len(groups) * 0.7 else "test"
            )
    return result


def subset(
    records: list[Prompt], split: Split, *, training: bool = False, leave_out: str | None = None
) -> list[Prompt]:
    if training and split == "test":
        raise ValueError("Held-out TEST cannot be used for training, calibration or tuning")
    groups = split_groups(records)
    return [
        r
        for r in records
        if groups[r.group_id] == split and (leave_out is None or r.category != leave_out)
    ]


def dataset_hash(records: list[Prompt]) -> str:
    data = "\n".join(r.model_dump_json() for r in sorted(records, key=lambda r: r.id))
    return hashlib.sha256(data.encode()).hexdigest()


def labels(
    records: list[Prompt], outputs: list[dict[str, Any]], tiers: list[str]
) -> dict[str, str]:
    from app.eval.verifiers import verify

    by_id = {r.id: r for r in records}
    completed = {
        (row["prompt_id"], row["tier"]): row
        for row in outputs
        if row.get("http_status") == 200
        and row["prompt_id"] in by_id
        and row.get("resolved_tier", row["tier"]) == row["tier"]
    }
    result: dict[str, str] = {}
    for record in records:
        if all((record.id, tier) in completed for tier in tiers):
            result[record.id] = next(
                (
                    tier
                    for tier in tiers
                    if verify(completed[record.id, tier]["text"], record.verifier).passed
                ),
                tiers[-1],
            )
    return result
