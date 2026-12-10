import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, cast

import pytest

from app.eval.dataset import Pair, load_tuning
from scripts.generate_semantic_pairs import ROOT, TEMPLATES, generate

DATASET = ROOT / "eval" / "semantic_pairs.jsonl"


def test_dataset_integrity_and_regeneration() -> None:
    raw = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines()]
    assert raw == generate()
    rows = [Pair.model_validate(row) for row in raw]
    assert len({row.id for row in rows}) == len(rows)
    assert len({tuple(sorted((row.text_a, row.text_b))) for row in rows}) == len(rows)
    groups: dict[str, set[str]] = defaultdict(set)
    templates: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        groups[row.group_id].add(row.split)
        if row.should_hit:
            templates[row.group_id].add(row.split)
    assert all(len(splits) == 1 for splits in groups.values())
    assert all(len(splits) == 1 for splits in templates.values())
    assert Counter(row.split for row in rows) == {"train": 400, "dev": 160, "test": 240}
    assert Counter(row.should_hit for row in rows) == {True: 240, False: 560}
    categories = Counter(row.category for row in rows if not row.should_hit)
    assert all(categories[category] >= 25 for category in TEMPLATES)
    assert categories["unrelated"] == 80


def test_tuning_loader_protects_heldout_split() -> None:
    for split in ("train", "dev"):
        rows = load_tuning(DATASET, cast(Any, split))
        assert rows and all(row.split == split for row in rows)
    with pytest.raises(ValueError, match="held-out"):
        load_tuning(DATASET, cast(Any, "test"))


def test_loader_rejects_invalid_schema(tmp_path: Path) -> None:
    source = tmp_path / "invalid.jsonl"
    source.write_text('{"split":"train"}\n', encoding="utf-8")
    with pytest.raises(ValueError):
        load_tuning(source, "train")
