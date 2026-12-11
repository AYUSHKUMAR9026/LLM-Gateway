"""Freeze train/dev selection, then evaluate the held-out split exactly once."""

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.eval.freshness_dataset import DATASET, load
from app.eval.metrics import wilson
from app.services import freshness


def identity(dataset: Path, year_window: int, year: int) -> dict[str, Any]:
    return {
        "dataset_sha256": hashlib.sha256(dataset.read_text(encoding="utf-8").encode()).hexdigest(),
        "lexicon_sha256": hashlib.sha256(
            freshness.LEXICON.read_text(encoding="utf-8").encode()
        ).hexdigest(),
        "classifier_sha256": hashlib.sha256(
            Path(freshness.__file__).read_text(encoding="utf-8").encode()
        ).hexdigest(),
        "year_window": year_window,
        "year": year,
    }


def evaluate(
    rows: list[dict[str, Any]], classifier: freshness.FreshnessClassifier, year: int
) -> dict[str, Any]:
    decisions = [
        {**row, "prediction": classifier.classify(row["prompt"], year=year)} for row in rows
    ]
    report: dict[str, Any] = {"samples": len(rows), "predictions": decisions}
    for label, name in (
        ("volatile", "volatile_recall"),
        ("semi_volatile", "semi_volatile_recall"),
        ("stable", "stable_false_skip_rate"),
    ):
        subset = [r for r in decisions if r["label"] == label]
        hits = sum(
            (r["prediction"] != "stable") if label == "stable" else (r["prediction"] == label)
            for r in subset
        )
        report[name] = {
            "count": hits,
            "n": len(subset),
            "rate": hits / len(subset) if subset else None,
            "wilson95": wilson(hits, len(subset)),
        }
    report["volatile_target_met"] = (
        report["volatile_recall"]["rate"] is not None and report["volatile_recall"]["rate"] >= 0.95
    )
    return report


def freeze(path: Path, dataset: Path = DATASET, *, year_window: int = 1, year: int = 2026) -> None:
    classifier = freshness.FreshnessClassifier(year_window=year_window)
    report = {
        "identity": identity(dataset, year_window, year),
        "frozen_at": datetime.now(UTC).isoformat(),
        "train": evaluate(load("train", dataset), classifier, year),
        "dev": evaluate(load("dev", dataset), classifier, year),
    }
    with path.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)


def finalize(selection: Path, output: Path, dataset: Path = DATASET) -> None:
    frozen = json.loads(selection.read_text(encoding="utf-8"))
    chosen = frozen["identity"]
    if chosen != identity(dataset, chosen["year_window"], chosen["year"]):
        raise ValueError("Frozen dataset, lexicon or classifier changed")
    classifier = freshness.FreshnessClassifier(year_window=chosen["year_window"])
    # Reserve the output before exposing any predictions. Existing output refuses reruns.
    with output.open("x", encoding="utf-8") as destination:
        rows = [
            row
            for line in dataset.read_text(encoding="utf-8").splitlines()
            if (row := json.loads(line))["split"] == "test"
        ]
        json.dump(
            {
                "identity": chosen,
                "evaluated_at": datetime.now(UTC).isoformat(),
                **evaluate(rows, classifier, chosen["year"]),
            },
            destination,
            indent=2,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze", type=Path)
    parser.add_argument("--selection", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.freeze:
        freeze(args.freeze)
    elif args.selection and args.output:
        finalize(args.selection, args.output)
    else:
        parser.error("Supply --freeze or --selection and --output")


if __name__ == "__main__":
    main()
