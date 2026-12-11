"""Calibrate on train/dev only. Held-out reporting has a separate entry point."""

import argparse
import asyncio
import hashlib
import json
import statistics
import time
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.eval.dataset import Pair, load_tuning
from app.eval.metrics import by_category, metrics
from app.eval.model_metadata import model_fingerprint
from app.services.embeddings import SentenceTransformerEmbedder
from app.services.match_guards import LEXICON_PATH, GuardPipeline
from app.services.verifier import CrossEncoderVerifier


async def similarities(rows: list[Pair], cache: Path) -> dict[str, float]:
    config = Settings(cache_embedding_workers=1)
    fingerprint = hashlib.sha256(
        "\n".join(row.model_dump_json() for row in rows).encode()
    ).hexdigest()
    identity = {
        "dataset_subset_hash": fingerprint,
        "model": config.cache_embedding_model,
        "sentence_transformers_version": version("sentence-transformers"),
        "weights_sha256": await asyncio.to_thread(model_fingerprint, config.cache_model_path),
    }
    if await asyncio.to_thread(cache.exists):
        data = json.loads(await asyncio.to_thread(cache.read_text))
        if data["identity"] != identity:
            raise ValueError("Similarity cache metadata mismatch")
        return {key: float(value) for key, value in data["scores"].items()}
    embedder = SentenceTransformerEmbedder(config)
    vectors: dict[str, list[float]] = {}
    try:
        await embedder.start()
        texts = list(dict.fromkeys(text for row in rows for text in (row.text_a, row.text_b)))
        for index in range(0, len(texts), 32):
            chunk = texts[index : index + 32]
            values = await asyncio.gather(*(embedder.embed(text) for text in chunk))
            vectors.update(zip(chunk, values, strict=True))
    finally:
        await embedder.close()
    scores = {
        row.id: sum(x * y for x, y in zip(vectors[row.text_a], vectors[row.text_b], strict=True))
        for row in rows
    }
    cache.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(
        cache.write_text, json.dumps({"identity": identity, "scores": scores}, indent=2)
    )
    return scores


def decisions(
    rows: list[Pair],
    scores: dict[str, float],
    threshold: float,
    guards: GuardPipeline | None,
    verifier: dict[str, float] | None = None,
    verifier_threshold: float = 0,
) -> list[bool]:
    return [
        scores[row.id] >= threshold
        and (guards is None or guards.evaluate(row.text_a, row.text_b) is None)
        and (verifier is None or verifier[row.id] >= verifier_threshold)
        for row in rows
    ]


def sweep(
    rows: list[Pair],
    scores: dict[str, float],
    guards: GuardPipeline | None,
    target: float,
    verifier: dict[str, float] | None = None,
) -> tuple[float, list[dict[str, Any]]]:
    table = []
    for threshold in [round(0.8 + i * 0.005, 3) for i in range(41)] + [1.0]:
        values = metrics(rows, decisions(rows, scores, threshold, guards, verifier))
        table.append({"threshold": threshold, **values})
    eligible = [row for row in table if row["hard_false_hit_rate"] <= target]
    if not eligible:
        return 1.0, table
    selected = max(eligible, key=lambda row: (row["recall"], row["threshold"]))
    return float(selected["threshold"]), table


def train_report(rows: list[Pair], guard: GuardPipeline) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name in guard.names:
        rejected = [not guard.check(name, row.text_a, row.text_b) for row in rows]
        true_rejections = sum(
            reject and not row.should_hit for row, reject in zip(rows, rejected, strict=True)
        )
        positives_rejected = sum(
            reject and row.should_hit for row, reject in zip(rows, rejected, strict=True)
        )
        result[name] = {
            "negative_rejections": true_rejections,
            "positive_rejections": positives_rejected,
            "rejection_precision": true_rejections / sum(rejected) if any(rejected) else None,
            "negative_recall": true_rejections / sum(not row.should_hit for row in rows),
            "pipeline_rejections": sum(
                guard.evaluate(row.text_a, row.text_b) == "guard_" + name for row in rows
            ),
            "without_guard": metrics(
                rows,
                decisions(
                    rows,
                    dict.fromkeys((r.id for r in rows), 1.0),
                    0.8,
                    GuardPipeline(disabled=(name,)),
                ),
            ),
        }
    durations = []
    for row in rows:
        began = time.perf_counter_ns()
        guard.evaluate(row.text_a, row.text_b)
        durations.append((time.perf_counter_ns() - began) / 1000)
    durations.sort()
    result["timing_us"] = {
        "p50": statistics.median(durations),
        "p95": durations[int(len(durations) * 0.95)],
    }
    return result


async def main(args: argparse.Namespace) -> None:
    train, dev = load_tuning(args.dataset, "train"), load_tuning(args.dataset, "dev")
    scores = await similarities(train + dev, args.similarities)
    guard = GuardPipeline()
    candidates: list[dict[str, Any]] = []
    verifier_scores: dict[str, dict[str, float]] = {}
    for path in args.verifier_model:
        verifier = CrossEncoderVerifier(path)
        times = []
        scored = {}
        try:
            await verifier.start()
            for row in dev:
                began = time.perf_counter()
                scored[row.id] = await verifier.score(
                    row.text_a, row.text_b, deadline=asyncio.get_running_loop().time() + 5
                )
                times.append((time.perf_counter() - began) * 1000)
        finally:
            await verifier.close()
        verifier_scores[str(path)] = scored
        candidates.append(
            {
                "model_path": str(path),
                "threshold": 0,
                "latency_p50_ms": statistics.median(times),
                "latency_p95_ms": sorted(times)[int(len(times) * 0.95)],
                "metrics": metrics(dev, decisions(dev, scores, 0.8, guard, scored)),
            }
        )
    selected, table_b = sweep(dev, scores, guard, args.target)
    _, table_a = sweep(dev, scores, None, args.target)
    configs: dict[str, Any] = {}
    for name, pipeline in (("A", None), ("B", guard)):
        accepted = decisions(dev, scores, selected, pipeline)
        configs[name] = {
            "overall": metrics(dev, accepted),
            "categories": by_category(dev, accepted),
        }
    for candidate in candidates:
        scored = verifier_scores[candidate["model_path"]]
        accepted = decisions(dev, scores, selected, guard, scored)
        candidate["at_accept_threshold"] = metrics(dev, accepted)
    experimental = (
        min(
            candidates,
            key=lambda c: (
                c["at_accept_threshold"]["false_hits"],
                -c["at_accept_threshold"]["recall"],
            ),
        )
        if candidates
        else None
    )
    if experimental:
        accepted = decisions(
            dev, scores, selected, guard, verifier_scores[experimental["model_path"]]
        )
        configs["C"] = {
            "overall": metrics(dev, accepted),
            "categories": by_category(dev, accepted),
            "model_path": experimental["model_path"],
            "verifier_threshold": 0,
        }
    # No adoption without measured improvement over the selected guard-only policy.
    b = configs["B"]["overall"]
    viable = [
        c
        for c in candidates
        if c["at_accept_threshold"]["false_hits"] < b["false_hits"]
        and c["at_accept_threshold"]["recall"] >= b["recall"] - 0.1
        and c["latency_p95_ms"] <= 20
    ]
    chosen = max(viable, key=lambda c: c["at_accept_threshold"]["recall"]) if viable else None
    report = {
        "date": datetime.now(UTC).isoformat(),
        "dataset_sha256": hashlib.sha256(args.dataset.read_bytes()).hexdigest(),
        "embedding_model": Settings().cache_embedding_model,
        "embedding_library_version": version("sentence-transformers"),
        "embedding_weights_sha256": await asyncio.to_thread(
            model_fingerprint, Settings().cache_model_path
        ),
        "guard_version": guard.version,
        "guard_sha256": hashlib.sha256(
            await asyncio.to_thread(LEXICON_PATH.read_bytes)
        ).hexdigest(),
        "candidate_threshold": 0.8,
        "accept_threshold": selected,
        "target": args.target,
        "verifier_enabled": chosen is not None,
        "verifier_selected": chosen,
        "verifier_candidates": candidates,
        "train": train_report(train, guard),
        "dev": configs,
        "sweep_A": table_a,
        "sweep_B": table_b,
        "dev_similarities": {row.id: scores[row.id] for row in dev},
        "dev_verifier_scores": verifier_scores,
        "dev_distributions": {
            category: {
                label: {
                    "count": len(values),
                    "min": min(values) if values else None,
                    "median": statistics.median(values) if values else None,
                    "max": max(values) if values else None,
                }
                for label, values in (
                    (
                        "positive",
                        [scores[r.id] for r in dev if r.category == category and r.should_hit],
                    ),
                    (
                        "negative",
                        [scores[r.id] for r in dev if r.category == category and not r.should_hit],
                    ),
                )
            }
            for category in sorted({row.category for row in dev})
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("eval/semantic_pairs.jsonl"))
    parser.add_argument(
        "--similarities", type=Path, default=Path("eval/reports/similarities-dev.json")
    )
    parser.add_argument("--output", type=Path, default=Path("eval/reports/calibration-dev.json"))
    parser.add_argument("--target", type=float, default=0.01)
    parser.add_argument("--verifier-model", action="append", type=Path, default=[])
    asyncio.run(main(parser.parse_args()))
