from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from test_cache_http import BODY, cache_hit_io_budget, enable, flush

from app.services.cache import CacheService
from app.services.embedding_queue import EmbedderBusy

__all__ = ["cache_hit_io_budget"]


@pytest.mark.usefixtures("cache_hit_io_budget")
@pytest.mark.parametrize(
    ("left", "right", "reason"),
    [
        ("Give Alice 10 dollars.", "Give Alice 100 dollars.", "guard_numeric"),
        ("Explain Python.", "Explain Java.", "guard_entity"),
        ("Alice paid Bob.", "Bob paid Alice.", "guard_order"),
        ("Delete the draft.", "Do not delete the draft.", "guard_polarity"),
        ("Is this safe for adults?", "Is this safe for children?", "guard_qualifier"),
        ("Explain binary search.", "Implement binary search.", "guard_task"),
        ("Explain `x + y`.", "Explain `x - y`.", "guard_code"),
        ("billing invoices arrive", "volcanoes erupt violently", "guard_overlap"),
    ],
)
def test_near_misses_never_hit(
    client: TestClient, auth: dict[str, str], left: str, right: str, reason: str
) -> None:
    enable(client)
    cache: CacheService = cast(Starlette, client.app).state.cache
    # Controlled cosine similarity 1.0 for every candidate, above both thresholds.
    with patch.object(cache.raw_embedder, "embed", new=AsyncMock(return_value=[1.0] + [0.0] * 383)):
        for prompt in (left, right):
            body: dict[str, Any] = {**BODY, "messages": [{"role": "user", "content": prompt}]}
            response = client.post("/v1/chat/completions", headers=auth, json=body)
            assert response.status_code == 200
            assert response.headers["X-Gateway-Cache"] == "miss"
            flush(client)
    assert cache.counters["guard_rejected:" + reason] == 1
    headers = {
        "Authorization": "Bearer "
        + cast(Starlette, client.app).state.settings.admin_token.get_secret_value()
    }
    stats = client.get("/admin/cache/stats", headers=headers).json()
    assert stats["skips_by_reason"]["guard_rejected:" + reason] == 1


def test_unsupported_language_skips_embedding(client: TestClient, auth: dict[str, str]) -> None:
    enable(client)
    cache: CacheService = cast(Starlette, client.app).state.cache
    with patch.object(cache.raw_embedder, "embed") as embed:
        response = client.post(
            "/v1/chat/completions",
            headers=auth,
            json={**BODY, "messages": [{"role": "user", "content": "\u4f60\u597d\u4e16\u754c"}]},
        )
        assert response.status_code == 200
        flush(client)
        embed.assert_not_called()
    assert cache.counters["unsupported_language"] == 1


@pytest.mark.usefixtures("cache_hit_io_budget")
@pytest.mark.parametrize(
    ("error", "score", "reason"),
    [
        (EmbedderBusy(), 1.0, "verifier_busy"),
        (RuntimeError(), 1.0, "verifier_error"),
        (TimeoutError(), 1.0, "verifier_timeout"),
        (None, -1.0, "verifier_rejected"),
        (None, float("nan"), "verifier_rejected"),
        (None, 1.0, "verifier_accepted"),
    ],
)
def test_verifier_miss_direction(
    client: TestClient, auth: dict[str, str], error: Exception | None, score: float, reason: str
) -> None:
    from types import SimpleNamespace

    enable(client)
    cache: CacheService = cast(Starlette, client.app).state.cache
    verify = AsyncMock(return_value=score, side_effect=error)
    cache.verifier = cast(Any, SimpleNamespace(score=verify))
    with patch.object(cache.raw_embedder, "embed", new=AsyncMock(return_value=[1.0] + [0.0] * 383)):
        for index, prompt in enumerate(("Explain account recovery", "Describe account recovery")):
            response = client.post(
                "/v1/chat/completions",
                headers=auth,
                json={**BODY, "messages": [{"role": "user", "content": prompt}]},
            )
            assert response.status_code == 200
            assert response.headers["X-Gateway-Cache"] == (
                "hit-semantic" if index == 1 and reason == "verifier_accepted" else "miss"
            )
            flush(client)
    assert verify.await_count == 1
    assert cache.counters[reason] == 1
