import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from app.services.embedding_queue import EmbedderBusy
from app.services.verifier import CrossEncoderVerifier


async def test_verifier_lifecycle_scores_errors_and_admission() -> None:
    class Model:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            assert kwargs["local_files_only"]

        def predict(self, pairs: list[list[str]]) -> list[float]:
            assert pairs == [["left", "right"]]
            return [0.9]

    class Module:
        CrossEncoder = Model

    verifier = CrossEncoderVerifier(Path("fixture-model"))
    try:
        with pytest.raises(RuntimeError, match="unavailable"):
            verifier._predict(['["left", "right"]'])
        with patch("app.services.verifier.importlib.import_module", return_value=Module):
            await verifier.start()
        deadline = asyncio.get_running_loop().time() + 1
        assert await verifier.score("left", "right", deadline=deadline) == 0.9
        verifier.scheduler.service_ms = 10000
        verifier.scheduler.last_probe = verifier.scheduler.clock()
        with pytest.raises(EmbedderBusy):
            await verifier.score("left", "right", deadline=deadline)
        verifier.scheduler.service_ms = 1
        with patch.object(verifier.model, "predict", return_value=[float("nan")]):
            with pytest.raises(ValueError, match="Non-finite"):
                await verifier.score("left", "right", deadline=deadline)
        with patch.object(verifier.model, "predict", side_effect=RuntimeError("model failure")):
            with pytest.raises(RuntimeError, match="model failure"):
                await verifier.score("left", "right", deadline=deadline)
    finally:
        await verifier.close()
