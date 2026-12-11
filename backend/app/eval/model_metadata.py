"""Weight identity without importing ML packages or reading evaluation results."""

import hashlib
from pathlib import Path


def model_fingerprint(path: Path) -> str:
    weights = path / "model.safetensors"
    if not weights.exists():
        return "unavailable"
    digest = hashlib.sha256()
    with weights.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
