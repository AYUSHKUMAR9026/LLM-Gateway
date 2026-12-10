"""Manual-only model preparation. Runtime never downloads verifier weights."""

import importlib
import json
from pathlib import Path

MODELS = {
    "cross-encoder/ms-marco-TinyBERT-L2-v2": "81d1926f67cb8eee2c2be17ca9f793c7c3bd20cc",
    "cross-encoder/ms-marco-MiniLM-L2-v2": "1b5cd67b15209f24824c50370e0397743aa9b787",
}


def main() -> None:
    hub = importlib.import_module("huggingface_hub")
    paths = {}
    for name, revision in MODELS.items():
        paths[name] = hub.snapshot_download(
            name, revision=revision, allow_patterns=["*.json", "vocab.txt", "model.safetensors"]
        )
    root = Path("/models")
    for artifact in root.rglob("*"):
        if not artifact.is_symlink():
            artifact.chmod(0o755 if artifact.is_dir() else 0o644)
    (root / "verifiers.json").write_text(json.dumps(paths, indent=2))


if __name__ == "__main__":
    main()
