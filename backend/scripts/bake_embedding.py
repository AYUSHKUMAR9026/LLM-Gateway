"""Build-time download only. Runtime uses local_files_only and offline environment."""

import importlib

SentenceTransformer = importlib.import_module("sentence_transformers").SentenceTransformer

model = SentenceTransformer(
    "sentence-transformers/all-MiniLM-L6-v2", device="cpu", trust_remote_code=False
)
model.save_pretrained("/opt/models/all-MiniLM-L6-v2")
