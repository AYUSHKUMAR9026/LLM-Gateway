import asyncio
from typing import Any, cast
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from test_cache_http import BODY, cache_hit_io_budget, enable, flush

from app.core.config import Settings
from app.db.models import CacheEntry
from app.main import create_app
from app.services.cache import CacheRecord, CacheService
from app.services.embedding_queue import EmbedderBusy
from app.services.verifier import CrossEncoderVerifier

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
    assert cache.counters["guard_rejected:" + reason] == 1, (
        dict(cache.counters),
        dict(response.headers),
    )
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


def test_open_semantic_guard_misses_without_embedding(
    client: TestClient, auth: dict[str, str]
) -> None:
    enable(client)
    cache: CacheService = cast(Starlette, client.app).state.cache
    with (
        patch.object(cache.semantic_guard, "acquire", return_value=None),
        patch.object(cache.raw_embedder, "embed") as embed,
    ):
        response = client.post(
            "/v1/chat/completions",
            headers={**auth, "X-Gateway-Cache-Control": "no-store"},
            json=BODY,
        )
        assert response.status_code == 200 and response.headers["X-Gateway-Cache"] == "miss"
        embed.assert_not_called()
    assert cache.counters["semantic_guard_skips"] == 1
    assert cache.counters["semantic_shed"] == 1


def test_cancelled_verifier_propagates_cancellation(client: TestClient) -> None:
    cache: CacheService = cast(Starlette, client.app).state.cache
    cache.verifier = cast(Any, AsyncMock(score=AsyncMock(side_effect=asyncio.CancelledError)))

    async def verify() -> None:
        with pytest.raises(asyncio.CancelledError):
            await cache._verify("Explain billing", "Describe billing")

    assert client.portal is not None
    client.portal.call(verify)
    assert cache.counters["verifier_cancelled"] == 1
    assert cache.counters["verifier_accepted"] == 0


@pytest.mark.usefixtures("cache_hit_io_budget")
def test_shadow_candidate_below_accept_floor_is_recorded(
    client: TestClient, auth: dict[str, str]
) -> None:
    enable(client, "semantic_shadow")
    cache: CacheService = cast(Starlette, client.app).state.cache
    vectors = [[1.0] + [0.0] * 383, [0.9, (1 - 0.9**2) ** 0.5] + [0.0] * 382]
    with patch.object(cache.raw_embedder, "embed", new=AsyncMock(side_effect=vectors)):
        for prompt in ("Explain account recovery", "Describe account recovery"):
            response = client.post(
                "/v1/chat/completions",
                headers=auth,
                json={**BODY, "messages": [{"role": "user", "content": prompt}]},
            )
            assert response.status_code == 200 and response.headers["X-Gateway-Cache"] == "miss"
            flush(client)
    admin = {"Authorization": "Bearer " + cache.settings.admin_token.get_secret_value()}
    shadow = client.get("/admin/cache/stats", headers=admin).json()["shadow"]
    assert shadow["would_hits"] == 0
    assert shadow["outcomes"]["would_reject:below_accept_threshold"] == 1


@pytest.mark.usefixtures("cache_hit_io_budget")
def test_foreign_candidate_is_rejected_even_if_vector_filter_fails(
    client: TestClient, auth: dict[str, str]
) -> None:
    enable(client)
    cache: CacheService = cast(Starlette, client.app).state.cache
    original = CacheRecord.from_row

    def foreign(row: CacheEntry) -> CacheRecord:
        return original(row).model_copy(update={"tenant_id": uuid4()})

    with patch.object(cache.raw_embedder, "embed", new=AsyncMock(return_value=[1.0] + [0.0] * 383)):
        client.post(
            "/v1/chat/completions",
            headers=auth,
            json={**BODY, "messages": [{"role": "user", "content": "Explain account recovery"}]},
        )
        flush(client)
        with patch.object(CacheRecord, "from_row", side_effect=foreign):
            response = client.post(
                "/v1/chat/completions",
                headers={**auth, "X-Gateway-Cache-Control": "no-store"},
                json={
                    **BODY,
                    "messages": [{"role": "user", "content": "Describe account recovery"}],
                },
            )
            assert response.status_code == 200 and response.headers["X-Gateway-Cache"] == "miss"
            assert response.json()["choices"][0]["message"]["content"].endswith(
                "Describe account recovery"
            )


def test_missing_verifier_weights_fail_open_and_shutdown_drains_vector_work(
    settings: Settings,
) -> None:
    settings.cache_verifier_enabled = True
    tasks: list[asyncio.Task[None]] = []
    release = asyncio.Event()
    original_close = CrossEncoderVerifier.close

    async def close_and_release(verifier: CrossEncoderVerifier) -> None:
        await original_close(verifier)
        release.set()

    with (
        patch.object(CrossEncoderVerifier, "start", new=AsyncMock(side_effect=OSError("weights"))),
        patch.object(CrossEncoderVerifier, "close", new=close_and_release),
    ):
        with TestClient(create_app(settings)) as client:
            cache: CacheService = cast(Starlette, client.app).state.cache
            verifier = cast(CrossEncoderVerifier, cache.verifier)
            assert cache.counters["verifier_startup_error"] == 1
            assert client.get("/healthz").status_code == 200

            async def pending() -> None:
                await release.wait()

            async def schedule() -> None:
                task = asyncio.create_task(pending())
                tasks.append(task)
                cache.vector_tasks.add(task)

            assert client.portal is not None
            client.portal.call(schedule)
            assert not tasks[0].done()
    assert verifier.scheduler.closed and tasks[0].done()
