import argparse
import asyncio
import json
import runpy
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from app.eval.calibrate import decisions, main, similarities, sweep, train_report
from app.eval.dataset import Pair
from app.eval.metrics import by_category, metrics, wilson
from app.eval.model_metadata import model_fingerprint
from app.services.match_guards import GuardPipeline


@pytest.mark.parametrize("module", ["calibrate", "finalize"])
def test_offline_cli_help_has_safe_split_controls(
    module: str, capsys: pytest.CaptureFixture[str]
) -> None:
    script = Path(__file__).parents[1] / "app/eval" / f"{module}.py"
    with patch.object(sys, "argv", [str(script), "--help"]), pytest.raises(SystemExit) as result:
        runpy.run_path(str(script), run_name="__main__")
    assert result.value.code == 0
    help_text = capsys.readouterr().out
    assert "--dataset" in help_text
    if module == "finalize":
        assert "--selection" in help_text and "--target" not in help_text
    else:
        assert "--target" in help_text and "--verifier-model" in help_text


def fixture_pairs(split: str = "dev") -> list[Pair]:
    return [
        Pair.model_validate(
            {
                "id": split + str(i),
                "group_id": split + str(i),
                "text_a": a,
                "text_b": b,
                "should_hit": hit,
                "category": category,
                "split": split,
            }
        )
        for i, (a, b, hit, category) in enumerate(
            [
                ("Explain account recovery", "Describe account recovery", True, "paraphrase"),
                ("Pay 10 dollars", "Pay 100 dollars", False, "changed_numbers"),
                ("Explain billing", "Volcanoes erupt", False, "unrelated"),
            ]
        )
    ]


def test_metrics_and_sweep() -> None:
    rows = fixture_pairs()
    scores = {rows[0].id: 0.95, rows[1].id: 0.96, rows[2].id: 0.1}
    guard = GuardPipeline()
    threshold, table = sweep(rows, scores, guard, 0.01)
    assert threshold == 0.95
    assert table and metrics(rows, decisions(rows, scores, threshold, guard))["recall"] == 1
    assert decisions(rows, scores, threshold, None) == [True, True, False]
    assert decisions(rows, scores, threshold, guard, {row.id: -1 for row in rows}) == [False] * 3
    assert set(by_category(rows, [True, False, False])) == {row.category for row in rows}
    assert wilson(0, 100) == pytest.approx([0, 0.0369934982])
    assert wilson(0, 0) is None
    with pytest.raises(ValueError, match="length"):
        metrics(rows, [])
    scores = dict.fromkeys(scores, 1.0)
    assert sweep(rows, scores, None, 0)[0] == 1.0
    assert train_report(rows, guard)["numeric"]["negative_rejections"] == 1


async def test_calibration_never_embeds_test_split(tmp_path: Path) -> None:
    rows = fixture_pairs("train") + fixture_pairs("dev") + fixture_pairs("test")
    source = tmp_path / "pairs.jsonl"
    source.write_text("".join(row.model_dump_json() + "\n" for row in rows))
    scores = {row.id: 0.95 if row.should_hit else 0.96 for row in rows if row.split != "test"}
    args = argparse.Namespace(
        dataset=source,
        similarities=tmp_path / "scores.json",
        output=tmp_path / "selection.json",
        target=0.01,
        verifier_model=[],
    )
    with patch("app.eval.calibrate.similarities", new=AsyncMock(return_value=scores)) as embed:
        with patch("app.eval.calibrate.version", return_value="fixture-version"):
            await main(args)
    assert all(row.split != "test" for row in embed.call_args.args[0])
    result = json.loads(args.output.read_text())
    assert result["accept_threshold"] == 0.95
    assert result["dev"]["B"]["overall"]["false_hits"] == 0
    assert not result["verifier_enabled"]


async def test_similarity_cache_and_model_fingerprint(tmp_path: Path) -> None:
    class Embedder:
        def __init__(self, *args: object) -> None:
            pass

        async def start(self) -> None:
            pass

        async def close(self) -> None:
            pass

        async def embed(self, text: str) -> list[float]:
            return [1.0, 0.0]

    rows = fixture_pairs()
    cache = tmp_path / "scores.json"
    with (
        patch("app.eval.calibrate.SentenceTransformerEmbedder", Embedder),
        patch("app.eval.calibrate.version", return_value="fixture-version"),
    ):
        scores = await similarities(rows, cache)
        assert scores == dict.fromkeys((row.id for row in rows), 1.0)
        assert await similarities(rows, cache) == scores
        with pytest.raises(ValueError, match="metadata mismatch"):
            await similarities(rows[:1], cache)
    assert model_fingerprint(tmp_path) == "unavailable"
    await asyncio.to_thread((tmp_path / "model.safetensors").write_bytes, b"fixture")
    assert len(model_fingerprint(tmp_path)) == 64


async def test_calibration_evaluates_two_verifiers(tmp_path: Path) -> None:
    class Verifier:
        def __init__(self, *args: object) -> None:
            pass

        async def start(self) -> None:
            pass

        async def close(self) -> None:
            pass

        async def score(self, *args: object, **kwargs: object) -> float:
            return 1.0

    rows = fixture_pairs("train") + fixture_pairs("dev")
    source = tmp_path / "pairs.jsonl"
    await asyncio.to_thread(
        source.write_text, "".join(row.model_dump_json() + "\n" for row in rows)
    )
    args = argparse.Namespace(
        dataset=source,
        similarities=tmp_path / "scores.json",
        output=tmp_path / "selection.json",
        target=0.01,
        verifier_model=[Path("tiny"), Path("mini")],
    )
    scores = {row.id: 0.95 for row in rows}
    with (
        patch("app.eval.calibrate.similarities", new=AsyncMock(return_value=scores)),
        patch("app.eval.calibrate.version", return_value="fixture-version"),
        patch("app.eval.calibrate.CrossEncoderVerifier", Verifier),
    ):
        await main(args)
    data = json.loads(args.output.read_text())
    assert len(data["verifier_candidates"]) == 2
    assert data["dev"]["C"]["overall"]["recall"] == 1
