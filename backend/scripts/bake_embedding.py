"""Build-time download only. Runtime uses local_files_only and offline environment."""

import importlib
from pathlib import Path

SentenceTransformer = importlib.import_module("sentence_transformers").SentenceTransformer

model = SentenceTransformer(
    "sentence-transformers/all-MiniLM-L6-v2", device="cpu", trust_remote_code=False
)
model.save_pretrained("/opt/models/all-MiniLM-L6-v2")
# Safetensors may be created with mode 0600 by the downloader. The runtime
# deliberately drops root, so bake readable artifacts instead of failing open.
for artifact in Path("/opt/models/all-MiniLM-L6-v2").rglob("*"):
    artifact.chmod(0o755 if artifact.is_dir() else 0o644)
