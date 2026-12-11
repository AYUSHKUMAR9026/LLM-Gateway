"""Pair metrics with Wilson score intervals, including explicit denominators."""

import math
from collections.abc import Sequence
from typing import Any

from app.eval.dataset import Pair


def wilson(hits: int, count: int) -> list[float] | None:
    if not count:
        return None
    z = 1.959963984540054
    p = hits / count
    denominator = 1 + z * z / count
    center = (p + z * z / (2 * count)) / denominator
    margin = z * math.sqrt(p * (1 - p) / count + z * z / (4 * count * count)) / denominator
    return [max(0.0, center - margin), min(1.0, center + margin)]


def metrics(rows: Sequence[Pair], accepted: Sequence[bool]) -> dict[str, Any]:
    if len(rows) != len(accepted):
        raise ValueError("Pair/decision length mismatch")
    tp = sum(row.should_hit and hit for row, hit in zip(rows, accepted, strict=True))
    fp = sum(not row.should_hit and hit for row, hit in zip(rows, accepted, strict=True))
    positives = sum(row.should_hit for row in rows)
    negatives = len(rows) - positives
    hard = [
        (row, hit)
        for row, hit in zip(rows, accepted, strict=True)
        if not row.should_hit and row.category != "unrelated"
    ]
    hard_fp = sum(hit for _, hit in hard)
    return {
        "pairs": len(rows),
        "positives": positives,
        "negatives": negatives,
        "true_hits": tp,
        "false_hits": fp,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / positives if positives else None,
        "recall_wilson95": wilson(tp, positives),
        "false_hit_rate": fp / negatives if negatives else None,
        "false_hit_wilson95": wilson(fp, negatives),
        "hard_negatives": len(hard),
        "hard_false_hits": hard_fp,
        "hard_false_hit_rate": hard_fp / len(hard) if hard else None,
        "hard_false_hit_wilson95": wilson(hard_fp, len(hard)),
    }


def by_category(rows: list[Pair], accepted: list[bool]) -> dict[str, Any]:
    return {
        category: metrics(
            [row for row in rows if row.category == category],
            [hit for row, hit in zip(rows, accepted, strict=True) if row.category == category],
        )
        for category in sorted({row.category for row in rows})
    }
