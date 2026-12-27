"""Bounded Phase 14 CPU smoke evaluation; independent of earlier held-out cases."""

import asyncio
import json

from app.core.config import Settings
from app.services.embeddings import SentenceTransformerEmbedder
from app.services.match_guards import GuardPipeline, definition_pair

PAIRS = [
    ("What is a bloom filter?", "What does a bloom filter mean?", True),
    ("What is a skip list?", "Define a skip list.", True),
    ("What is packet switching?", "What does packet switching mean?", True),
    ("What is a mutex?", "What does a mutex mean?", True),
    ("What is a bloom filter?", "What is the false positive rate of a bloom filter?", False),
    ("What is a skip list?", "What is a linked list?", False),
    ("What is HTTP 401?", "What is HTTP 403?", False),
    ("What is 3+4?", "What is 3+5?", False),
    ("What is 30 seconds?", "What is 30 minutes?", False),
    ("What is Kyoto?", "What is Tokyo?", False),
    ("What is Alice Smith?", "What is Alice Jones?", False),
    ("What is 2024-01-01?", "What is 2025-01-01?", False),
    ("What is a mutex?", "What is not a mutex?", False),
    ("What is Python?", "What is Java?", False),
    ("What is a mutex?", "Explain a mutex in JSON", False),
    ("What is my balance?", "What does my balance mean?", False),
    ("What is the date today?", "What does the date today mean?", False),
    ("What is a semaphore?", "Implement a semaphore in Rust", False),
]


async def main() -> None:
    settings = Settings(cache_embedding_workers=1, cache_embedding_intraop_threads=2)
    model = SentenceTransformerEmbedder(settings)
    guard = GuardPipeline()
    await model.start()
    try:
        for left, right, safe in PAIRS:
            a, b = await model.embed(left), await model.embed(right)
            score = sum(x * y for x, y in zip(a, b, strict=True))
            reason = guard.evaluate(left, right)
            gate = definition_pair(left, right)
            accepted = score >= settings.cache_similarity_threshold and reason is None and gate
            print(
                json.dumps(
                    {
                        "left": left,
                        "right": right,
                        "safe": safe,
                        "similarity": round(score, 5),
                        "guard": reason,
                        "definition_gate": gate,
                        "accepted": accepted,
                    }
                )
            )
    finally:
        await model.close()


if __name__ == "__main__":
    asyncio.run(main())
