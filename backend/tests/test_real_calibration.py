import argparse
import asyncio
import json
import os
from pathlib import Path

import pytest

from app.eval.calibrate import main
from app.eval.dataset import load_tuning
from app.services.verifier import CrossEncoderVerifier

ROOT = Path(__file__).resolve().parents[1]
pytestmark = [
    pytest.mark.real_model,
    pytest.mark.skipif(os.getenv("RUN_REAL_MODEL") != "1", reason="manual model evaluation"),
]


async def test_real_dev_calibration_reproduces(tmp_path: Path) -> None:
    expected = json.loads((ROOT / "eval/reports/calibration-dev.json").read_text())
    args = argparse.Namespace(
        dataset=ROOT / "eval/semantic_pairs.jsonl",
        similarities=tmp_path / "scores.json",
        output=tmp_path / "dev.json",
        target=0.01,
        verifier_model=[],
    )
    await main(args)
    actual = json.loads(args.output.read_text())
    assert actual["accept_threshold"] == pytest.approx(expected["accept_threshold"], abs=0.005)
    assert (
        actual["dev"]["B"]["overall"]["false_hits"] == expected["dev"]["B"]["overall"]["false_hits"]
    )
    assert actual["dev"]["B"]["overall"]["recall"] == expected["dev"]["B"]["overall"]["recall"]


async def test_real_verifiers_reproduce_dev_scores() -> None:
    expected = json.loads((ROOT / "eval/reports/calibration-dev.json").read_text())
    rows = load_tuning(ROOT / "eval/semantic_pairs.jsonl", "dev")
    for candidate in expected["verifier_candidates"]:
        path = candidate["model_path"]
        verifier = CrossEncoderVerifier(Path(path))
        try:
            await verifier.start()
            for row in rows:
                score = await verifier.score(
                    row.text_a, row.text_b, deadline=asyncio.get_running_loop().time() + 5
                )
                assert score == pytest.approx(
                    expected["dev_verifier_scores"][path][row.id], abs=1e-4
                )
        finally:
            await verifier.close()
