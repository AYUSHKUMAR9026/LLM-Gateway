import asyncio
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from test_semantic_calibration import fixture_pairs

from app.core.config import Settings
from app.eval.finalize import finalize, reserve_output, write_exclusive
from app.services.match_guards import LEXICON_PATH


class FixtureModel:
    def __init__(self, *args: object) -> None:
        pass

    async def start(self) -> None:
        pass

    async def close(self) -> None:
        pass

    async def embed(self, text: str) -> list[float]:
        return [1.0, 0.0]

    async def score(self, *args: object, **kwargs: object) -> float:
        return 1.0


@pytest.mark.parametrize("with_verifier", [False, True])
async def test_frozen_final_report_and_exclusive_output(
    tmp_path: Path, with_verifier: bool
) -> None:
    rows = fixture_pairs("train") + fixture_pairs("dev") + fixture_pairs("test")
    source = tmp_path / "pairs.jsonl"
    content = "".join(row.model_dump_json() + "\n" for row in rows)
    await asyncio.to_thread(source.write_bytes, content.encode())
    selection = tmp_path / "selection.json"
    selected = {
        "dataset_sha256": hashlib.sha256(content.encode()).hexdigest(),
        "guard_sha256": hashlib.sha256(LEXICON_PATH.read_bytes()).hexdigest(),
        "embedding_model": Settings().cache_embedding_model,
        "embedding_weights_sha256": "fixture-weights",
        "embedding_library_version": "fixture-version",
        "accept_threshold": 0.95,
        "verifier_candidates": [{"model_path": "fixture"}] if with_verifier else [],
        "dev": {"C": {"model_path": "fixture", "verifier_threshold": 0}} if with_verifier else {},
    }
    await asyncio.to_thread(selection.write_text, json.dumps(selected))
    output = tmp_path / "test.json"
    with (
        patch("app.eval.finalize.SentenceTransformerEmbedder", FixtureModel),
        patch("app.eval.finalize.CrossEncoderVerifier", FixtureModel),
        patch("app.eval.finalize.model_fingerprint", return_value="fixture-weights"),
        patch("app.eval.finalize.version", return_value="fixture-version"),
    ):
        await finalize(source, selection, output)
        with pytest.raises(ValueError, match="already exists"):
            await finalize(source, selection, output)
        for key, message in (
            ("dataset_sha256", "Dataset"),
            ("guard_sha256", "Guard"),
            ("embedding_model", "Embedding model"),
            ("embedding_weights_sha256", "Embedding weights"),
            ("embedding_library_version", "Embedding library"),
        ):
            changed = {**selected, key: "different"}
            await asyncio.to_thread(selection.write_text, json.dumps(changed))
            with pytest.raises(ValueError, match=message):
                await finalize(source, selection, tmp_path / "other.json")
    result = json.loads(output.read_text())
    assert result["configurations"]["A"]["overall"]["pairs"] == 3
    assert result["configurations"]["B"]["overall"]["false_hits"] == 0
    if with_verifier:
        assert result["configurations"]["C"]["overall"]["false_hits"] == 0
    with pytest.raises(FileExistsError):
        reserve_output(output)
    with pytest.raises(FileExistsError):
        write_exclusive(output, {})
