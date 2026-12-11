"""One-time held-out report using a frozen dev selection; never tunes parameters."""

import argparse
import asyncio
import hashlib
import json
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.eval.dataset import Pair
from app.eval.metrics import by_category, metrics
from app.eval.model_metadata import model_fingerprint
from app.services.embeddings import SentenceTransformerEmbedder
from app.services.match_guards import LEXICON_PATH, GuardPipeline
from app.services.verifier import CrossEncoderVerifier


async def finalize(dataset: Path, selection: Path, output: Path) -> None:
    if await asyncio.to_thread(output.exists):
        raise ValueError(
            "Held-out output already exists; do not re-evaluate or tune on test results"
        )
    selected = json.loads(await asyncio.to_thread(selection.read_text))
    source = await asyncio.to_thread(dataset.read_bytes)
    if hashlib.sha256(source).hexdigest() != selected["dataset_sha256"]:
        raise ValueError("Dataset differs from frozen selection")
    if (
        hashlib.sha256(await asyncio.to_thread(LEXICON_PATH.read_bytes)).hexdigest()
        != selected["guard_sha256"]
    ):
        raise ValueError("Guard lexicon differs from frozen selection")
    if Settings().cache_embedding_model != selected["embedding_model"]:
        raise ValueError("Embedding model differs from frozen selection")
    if selected.get("embedding_weights_sha256") != await asyncio.to_thread(
        model_fingerprint, Settings().cache_model_path
    ):
        raise ValueError("Embedding weights differ from frozen selection")
    if selected.get("embedding_library_version") != version("sentence-transformers"):
        raise ValueError("Embedding library differs from frozen selection")
    await asyncio.to_thread(reserve_output, output)
    rows = [
        Pair.model_validate(row)
        for line in source.decode().splitlines()
        if (row := json.loads(line))["split"] == "test"
    ]
    guard = GuardPipeline()
    embedder = SentenceTransformerEmbedder(Settings(cache_embedding_workers=1))
    scores: dict[str, float] = {}
    try:
        await embedder.start()
        for row in rows:
            left, right = await asyncio.gather(
                embedder.embed(row.text_a), embedder.embed(row.text_b)
            )
            scores[row.id] = sum(x * y for x, y in zip(left, right, strict=True))
    finally:
        await embedder.close()
    verifier_scores: dict[str, dict[str, float]] = {}
    for candidate in selected["verifier_candidates"]:
        path = candidate["model_path"]
        verifier = CrossEncoderVerifier(Path(path))
        verifier_scores[path] = {}
        try:
            await verifier.start()
            for row in rows:
                verifier_scores[path][row.id] = await verifier.score(
                    row.text_a, row.text_b, deadline=asyncio.get_running_loop().time() + 5
                )
        finally:
            await verifier.close()
    configurations: dict[str, Any] = {}
    for name in ("A", "B", "C"):
        if name == "C" and "C" not in selected["dev"]:
            configurations[name] = {"status": "verifier not evaluated"}
            continue
        accepted = [
            scores[row.id] >= selected["accept_threshold"]
            and (name == "A" or guard.evaluate(row.text_a, row.text_b) is None)
            and (
                name != "C"
                or verifier_scores[selected["dev"]["C"]["model_path"]][row.id]
                >= selected["dev"]["C"]["verifier_threshold"]
            )
            for row in rows
        ]
        configurations[name] = {
            "overall": metrics(rows, accepted),
            "categories": by_category(rows, accepted),
            "accepted_ids": [row.id for row, hit in zip(rows, accepted, strict=True) if hit],
        }
    report = {
        "date": datetime.now(UTC).isoformat(),
        "selection_sha256": hashlib.sha256(
            await asyncio.to_thread(selection.read_bytes)
        ).hexdigest(),
        "selection": selected,
        "configurations": configurations,
        "similarities": scores,
        "verifier_scores": verifier_scores,
        "note": "Frozen dev parameters; no post-test adjustment is permitted.",
    }
    # Exclusive creation prevents accidentally overwriting the sole held-out report.
    await asyncio.to_thread(write_exclusive, output, report)


def write_exclusive(output: Path, report: dict[str, Any]) -> None:
    with output.open("x", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)


def reserve_output(output: Path) -> None:
    with output.with_suffix(".started").open("x", encoding="utf-8") as handle:
        handle.write("Held-out evaluation started; do not tune or run it again.\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("eval/semantic_pairs.jsonl"))
    parser.add_argument("--selection", type=Path, default=Path("eval/reports/calibration-dev.json"))
    parser.add_argument("--output", type=Path, default=Path("eval/reports/test-final.json"))
    args = parser.parse_args()
    asyncio.run(finalize(args.dataset, args.selection, args.output))
