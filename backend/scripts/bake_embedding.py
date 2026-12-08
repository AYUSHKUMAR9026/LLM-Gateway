"""Build-time download only. Runtime uses local_files_only and offline environment."""

from sentence_transformers import SentenceTransformer

model = SentenceTransformer(
    "sentence-transformers/all-MiniLM-L6-v2", device="cpu", trust_remote_code=False
)
model.save_pretrained("/opt/models/all-MiniLM-L6-v2")
