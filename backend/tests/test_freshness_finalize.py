import json
import runpy
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from app.eval.freshness_finalize import evaluate, finalize, freeze, main
from app.services.freshness import FreshnessClassifier


def test_freeze_and_single_use_finalize_on_fixture(tmp_path: Path) -> None:
    dataset = tmp_path / "fixture.jsonl"
    rows = [
        {"split": split, "label": label, "prompt": prompt}
        for split in ("train", "dev", "test")
        for label, prompt in (
            ("volatile", "weather today"),
            ("semi_volatile", "latest books"),
            ("stable", "explain algebra"),
        )
    ]
    dataset.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    selection, output = tmp_path / "selection.json", tmp_path / "test.json"
    freeze(selection, dataset)
    assert set(json.loads(selection.read_text())) == {"identity", "frozen_at", "train", "dev"}
    with pytest.raises(FileExistsError):
        freeze(selection, dataset)
    finalize(selection, output, dataset)
    report = json.loads(output.read_text())
    assert report["samples"] == 3 and report["volatile_target_met"]
    assert report["volatile_recall"]["rate"] == 1
    assert report["semi_volatile_recall"]["rate"] == 1
    assert report["stable_false_skip_rate"]["rate"] == 0
    with pytest.raises(FileExistsError):
        finalize(selection, output, dataset)
    dataset.write_text(dataset.read_text() + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Frozen"):
        finalize(selection, tmp_path / "changed.json", dataset)
    assert evaluate([], FreshnessClassifier(), 2026)["volatile_recall"]["rate"] is None


def test_finalize_cli() -> None:
    with (
        patch.object(sys, "argv", ["freshness", "--freeze", "selection.json"]),
        patch("app.eval.freshness_finalize.freeze") as freeze_call,
    ):
        main()
        freeze_call.assert_called_once_with(Path("selection.json"))
    with (
        patch.object(sys, "argv", ["freshness", "--selection", "s.json", "--output", "o.json"]),
        patch("app.eval.freshness_finalize.finalize") as finalize_call,
    ):
        main()
        finalize_call.assert_called_once_with(Path("s.json"), Path("o.json"))
    with patch.object(sys, "argv", ["freshness"]), pytest.raises(SystemExit):
        main()
    with patch.object(sys, "argv", ["freshness"]), pytest.raises(SystemExit):
        runpy.run_module("app.eval.freshness_finalize", run_name="__main__")
