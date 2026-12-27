"""Fresh bounded safety evaluation. Synthetic responses; real local embeddings."""

import asyncio
import json
import time
from dataclasses import dataclass
from decimal import Decimal
from uuid import uuid4

from app.core.auth import AuthContext
from app.core.config import Settings
from app.db.session import Database
from app.schemas.chat import ChatRequest, NormalizedResponse
from app.services.cache import CacheRecord, CacheResult, CacheService
from app.services.cache_policy import CachePolicy
from app.services.embeddings import SentenceTransformerEmbedder
from app.services.equivalence import canonical
from app.services.match_guards import definition_pair
from app.services.redis_metrics import RedisMetrics


@dataclass(frozen=True)
class Pair:
    query: str
    candidate: str
    answer: str
    safe: bool


SUBJECTS = (
    "cuckoo hashing",
    "quorum sensing",
    "spectral leakage",
    "PageRank",
    "heap fragmentation",
    "Bayesian inference",
    "topological sorting",
    "redox potential",
    "Brownian motion",
    "packet encapsulation",
    "Fourier transform",
    "shared memory",
    "tail recursion",
    "affine transformation",
    "entropy coding",
    "gene expression",
)


def pairs() -> list[Pair]:
    cases: list[Pair] = []
    for index in range(16):
        a, b = 127 + index * 13, 31 + index * 7
        expression, answer = f"{a}+{b}", str(a + b)
        for query in (
            f"What is {a} + {b}?",
            f"Calculate {expression}",
            f"What is the answer to {expression}?",
        ):
            cases.append(Pair(query, expression, answer, True))
        negative = (
            f"{a}+{b + 1}",
            f"{a}-{b}",
            f"{b}-{a}",
            f"{a}*{b}",
            f"{expression} kilograms",
            f"Do not calculate {expression}",
            f"Calculate {expression} in hexadecimal",
            f"Calculate {expression} and explain each step",
            f"What is {expression} modulo 7?",
        )
        cases.extend(Pair(query, expression, answer, False) for query in negative)
        cases.append(Pair(f"Calculate {expression}", expression, str(a + b + 1), False))
    for index, subject in enumerate(SUBJECTS):
        seed, answer = f"What is {subject}?", f"Definition of {subject}."
        for query in (
            f"Define {subject}.",
            f"What does {subject} mean?",
            f"Explain the meaning of {subject}.",
        ):
            cases.append(Pair(query, seed, answer, True))
        negatives = (
            f"Define {SUBJECTS[(index + 1) % len(SUBJECTS)]}",
            f"What is the time complexity of {subject}?",
            f"What is not {subject}?",
            f"Define {subject} in JSON",
            f"Implement {subject} in Rust",
            f"Define {subject} in Python",
            f"What is {subject} in 2031?",
            f"What is my {subject}?",
            f"Explain how to implement {subject}",
            f"Compare {subject} with {SUBJECTS[(index + 2) % len(SUBJECTS)]}",
        )
        cases.extend(Pair(query, seed, answer, False) for query in negatives)
    return cases


def metrics(observations: list[tuple[bool, bool]]) -> dict[str, float | int]:
    tp = sum(safe and accepted for safe, accepted in observations)
    fp = sum(not safe and accepted for safe, accepted in observations)
    tn = sum(not safe and not accepted for safe, accepted in observations)
    fn = sum(safe and not accepted for safe, accepted in observations)
    return {
        "samples": len(observations),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "false_hit_rate": fp / max(1, fp + tn),
        "precision": tp / max(1, tp + fp),
        "recall": tp / max(1, tp + fn),
    }


async def main() -> None:
    settings = Settings(cache_embedding_workers=1, cache_embedding_intraop_threads=2)
    database = Database(settings)
    embedder = SentenceTransformerEmbedder(settings)
    cache = CacheService(database.sessions, settings, RedisMetrics(), embedder=embedder)
    await embedder.start()
    cases = pairs()
    texts = list(dict.fromkeys(text for pair in cases for text in (pair.query, pair.candidate)))
    vectors: dict[str, list[float]] = {}
    for offset in range(0, len(texts), 32):
        batch = texts[offset : offset + 32]
        values = await asyncio.to_thread(embedder._encode_many, batch)
        vectors.update(zip(batch, values, strict=True))
    context = AuthContext(
        uuid4(),
        "evaluation",
        uuid4(),
        None,
        credential_mode="byok",
        cache_mode="semantic",
        similarity_threshold=Decimal("0.95"),
    )
    before, after = [], []
    try:
        for pair in cases:
            similarity = sum(
                a * b for a, b in zip(vectors[pair.query], vectors[pair.candidate], strict=True)
            )
            request = ChatRequest.model_validate(
                {
                    "model": "auto",
                    "messages": [{"role": "user", "content": pair.query}],
                    "temperature": 0,
                }
            )
            result = CacheResult(
                request,
                context,
                CachePolicy(True, True, True),
                key="query",
                fingerprint="evaluation",
                ttl_seconds_used=600,
            )
            response = NormalizedResponse.model_validate(
                {
                    "id": "fixture",
                    "model": "auto",
                    "choices": [{"message": {"content": pair.answer}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
            )
            entry = CacheRecord(
                id=uuid4(),
                tenant_id=context.tenant_id,
                scope_key="",
                model_alias="auto",
                context_fingerprint="evaluation",
                request_hash="candidate",
                source_text=pair.candidate,
                embedding_model=embedder.model_name,
                response=response,
                original_cost=Decimal(0),
                original_provider="mock",
                original_model="fixture",
                created=time.time(),
                expires=time.time() + 600,
                source_request_id=uuid4(),
                mode="semantic",
            )
            baseline = (
                similarity >= 0.95
                and cache.pair_guards.evaluate(pair.query, pair.candidate) is None
                and definition_pair(pair.query, pair.candidate)
            )
            accepted = await cache._check_candidate(
                result, entry, similarity, canonical(pair.query)
            )
            before.append((pair.safe, baseline))
            after.append((pair.safe, accepted))
            if accepted and not pair.safe:
                print(
                    json.dumps(
                        {
                            "false_hit": pair.query,
                            "candidate": pair.candidate,
                            "method": result.match_method,
                        }
                    )
                )
        print(
            json.dumps(
                {
                    "embedding_model": embedder.model_name,
                    "baseline": metrics(before),
                    "updated": metrics(after),
                },
                indent=2,
            )
        )
    finally:
        await cache.close()
        await database.close()


if __name__ == "__main__":
    asyncio.run(main())
