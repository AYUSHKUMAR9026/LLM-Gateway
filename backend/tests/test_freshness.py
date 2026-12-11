import json
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_cache_http import BODY, enable, flush
from test_tenants import admin_headers, app_of

from app.core.auth import AuthContext
from app.core.config import Settings
from app.eval.freshness_dataset import DATASET, load
from app.services.freshness import FreshnessClass, FreshnessClassifier, skip_reason, ttl_seconds
from scripts.generate_freshness_prompts import generate


@pytest.mark.parametrize("row", load("train") + load("dev"), ids=lambda r: str(r["id"]))
def test_train_dev_classifier(row: dict[str, Any]) -> None:
    assert FreshnessClassifier().classify(row["prompt"], year=2026) == row["label"]


def test_dataset_integrity_and_heldout_guard() -> None:
    rows = [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines()]
    assert rows == generate()
    assert len(rows) >= 300 and len({r["id"] for r in rows}) == len(rows)
    assert sum(r["tricky"] for r in rows) >= 60
    assert Counter(r["split"] for r in rows) == {"train": 150, "dev": 60, "test": 90}
    groups: dict[str, set[str]] = {}
    for row in rows:
        groups.setdefault(row["group_id"], set()).add(row["split"])
    assert all(len(splits) == 1 for splits in groups.values())
    with pytest.raises(ValueError, match="Held-out"):
        load(cast(Any, "test"))
    from app.eval.freshness_finalize import identity

    reports = DATASET.parent / "reports" / "phase7b"
    if (reports / "freshness-selection.json").exists():
        selection = json.loads((reports / "freshness-selection.json").read_text())
        heldout = json.loads((reports / "freshness-heldout.json").read_text())
        binding = json.loads((reports / "freshness-identity-normalization.json").read_text())
        assert heldout["identity"] == selection["identity"] == binding["original_identity"]
        assert binding["normalized_identity"] == identity(DATASET, 1, 2026)
        assert len(heldout["predictions"]) == 90


@pytest.mark.parametrize("classification", ["volatile", "semi_volatile", "stable"])
@pytest.mark.parametrize("policy", ["off", "standard", "strict"])
def test_policy(classification: FreshnessClass, policy: str) -> None:
    expected = (
        "freshness_volatile"
        if classification == "volatile"
        else "freshness_strict"
        if classification == "semi_volatile" and policy == "strict"
        else None
    )
    assert skip_reason(classification, policy) == (None if policy == "off" else expected)


def test_ttl_caps_jitter_and_header(settings: Settings) -> None:
    context = AuthContext(uuid4(), "test", uuid4(), None, cache_ttl_seconds=10000)
    for factor in (0.9, 1.0, 1.1):
        assert ttl_seconds(context, settings, "stable", jitter=factor) == int(10000 * factor)
        assert ttl_seconds(context, settings, "semi_volatile", jitter=factor) == min(
            3600, int(3600 * factor)
        )
        assert ttl_seconds(context, settings, "stable", request_ttl="30", jitter=factor) <= 30
        assert ttl_seconds(context, settings, "stable", model_ttl=20, jitter=factor) <= 20
        assert (
            ttl_seconds(
                replace(context, cache_max_ttl_seconds=10), settings, "stable", jitter=factor
            )
            <= 10
        )
        assert (
            ttl_seconds(
                context,
                settings.model_copy(update={"cache_max_ttl_seconds": 5}),
                "stable",
                jitter=factor,
            )
            <= 5
        )
        assert ttl_seconds(context, settings, "stable", request_ttl="999999", jitter=factor) == int(
            10000 * factor
        )
        for header in ("bad", "0", "-2"):
            assert ttl_seconds(
                context, settings, "stable", request_ttl=header, jitter=factor
            ) == int(10000 * factor)
    assert (
        ttl_seconds(replace(context, freshness_policy="off"), settings, "semi_volatile", jitter=1)
        == 10000
    )
    assert (
        ttl_seconds(replace(context, cache_ttl_seconds=None), settings, "stable", jitter=1)
        == settings.cache_default_ttl_seconds
    )
    for _ in range(100):
        assert 9000 <= ttl_seconds(context, settings, "stable") <= 11000


@pytest.mark.parametrize(
    "text,year,window,expected",
    [
        ("What happens in 2026?", 2026, 1, "semi_volatile"),
        ("What happens in 2028?", 2026, 1, "stable"),
        ("What happens in 2028?", 2026, 2, "semi_volatile"),
        ("Explain the history of 2026", 2026, 1, "stable"),
        ("What is today's date?", 2026, 1, "volatile"),
        ("Explain a date column in SQL", 2026, 1, "stable"),
        ("What is the latest version of Python?", 2026, 1, "semi_volatile"),
        ("Print the variable now", 2026, 1, "stable"),
        ("Explain electrical current but show stock prices too", 2026, 1, "volatile"),
    ],
)
def test_year_window_and_tricky_contexts(text: str, year: int, window: int, expected: str) -> None:
    assert FreshnessClassifier(year_window=window).classify(text, year=year) == expected


@pytest.mark.parametrize("mode", ["exact", "semantic"])
@pytest.mark.parametrize("policy", ["standard", "strict", "off"])
def test_freshness_cache_paths(
    client: TestClient, auth: dict[str, str], mode: str, policy: str
) -> None:
    state = app_of(client).state
    state.settings.cache_command_timeout = 0.5
    state.settings.cache_lookup_timeout_ms = 1000
    state.settings.cache_semantic_vector_timeout_ms = 1000
    enable(client, mode, freshness_policy=policy)
    for prompt, classification in (
        ("weather today", "volatile"),
        ("latest version of Python", "semi_volatile"),
        ("explain binary search", "stable"),
    ):
        body = {**BODY, "messages": [{"role": "user", "content": prompt}]}
        reason = skip_reason(cast(FreshnessClass, classification), policy)
        for _ in range(2):
            response = client.post("/v1/chat/completions", headers=auth, json=body)
            assert response.status_code == 200
            if reason:
                assert response.headers["X-Gateway-Cache"] == "skip"
                assert response.headers["X-Gateway-Cache-Reason"] == reason
            flush(client)
        if not reason:
            assert response.headers["X-Gateway-Cache"] == "hit-exact"
    stats = client.get("/admin/cache/freshness/stats", headers=admin_headers(client)).json()
    assert stats["classes"] == {"stable": 2, "semi_volatile": 2, "volatile": 2}
    assert stats["policies"][policy]["requests"] == 6
    assert stats["skipped"] == (4 if policy == "strict" else 2 if policy == "standard" else 0)
    assert (
        client.get("/admin/cache/stats", headers=admin_headers(client)).json()["freshness"][
            "classes"
        ]
        == stats["classes"]
    )
    from test_logging import logs

    rows = logs(client)
    assert sum(row.cache_skip_reason == "freshness_volatile" for row in rows) == (
        0 if policy == "off" else 2
    )
    assert sum(row.cache_skip_reason == "freshness_strict" for row in rows) == (
        2 if policy == "strict" else 0
    )


def test_reclassification_before_lookup_and_store(
    client: TestClient, auth: dict[str, str], tmp_path: Path
) -> None:
    enable(client, "exact")
    cache = app_of(client).state.cache
    assert client.portal is not None

    async def exercise() -> None:
        from conftest import TEST_KEY

        from app.schemas.chat import ChatRequest

        context = await app_of(client).state.authenticator.authenticate(TEST_KEY)
        result = cache.eligible(ChatRequest(**BODY), context, True, "")
        inflight = cache.eligible(ChatRequest(**BODY), context, True, "")
        from app.services.freshness import LEXICON

        data = json.loads(LEXICON.read_text(encoding="utf-8"))
        data["version"] = "changed"
        data["volatile"].append("hello world")
        path = tmp_path / "rules.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        cache.freshness = FreshnessClassifier(path)
        cache.delivered(inflight, None, uuid4(), None, True, None)
        assert not inflight.policy.store and cache.queue.qsize() == 0
        with patch.object(cache.redis, "command") as command:
            assert not (await cache.lookup(result)).hit
            command.assert_not_called()
        assert result.reason == "freshness_volatile" and not result.policy.store

    client.portal.call(exercise)


@pytest.mark.parametrize("mode", ["exact", "semantic"])
def test_entry_metadata_and_ttl_shortening_at_lookup(
    client: TestClient, auth: dict[str, str], mode: str
) -> None:
    from datetime import timedelta
    from uuid import UUID

    from sqlalchemy import select

    from app.db.models import CacheEntry
    from app.schemas.chat import ChatRequest
    from app.services.cache import decode, encode
    from app.services.cache_policy import keys

    state = app_of(client).state
    state.settings.cache_command_timeout = 0.5
    state.settings.cache_lookup_timeout_ms = 1000
    state.settings.cache_semantic_vector_timeout_ms = 1000
    tenant = enable(client, mode, ttl=10000, cache_max_ttl_seconds=200)
    assert (
        client.post(
            "/v1/chat/completions", headers={**auth, "X-Gateway-Cache-TTL": "10"}, json=BODY
        ).status_code
        == 200
    )
    flush(client)
    assert client.portal is not None

    async def age_entry() -> None:
        cache = state.cache
        request = ChatRequest(**BODY)
        key, _ = keys(
            request, UUID(tenant), "", cache.generations.capture(UUID(tenant), request.model)
        )
        blob = await cache.redis.command("GET", cache.redis_key(key))
        assert blob is not None
        entry = decode(blob, cache.settings.cache_max_entry_bytes)
        assert entry.freshness_class == "stable" and entry.lexicon_version == "freshness-en-v1"
        assert entry.ttl_seconds_used is not None and 9 <= entry.ttl_seconds_used <= 10
        assert entry.expires - entry.created == entry.ttl_seconds_used
        entry.created -= 3
        await cache.redis.command("SETEX", cache.redis_key(key), 10, encode(entry))
        if mode == "semantic":
            async with state.database.sessions.begin() as session:
                row = await session.scalar(select(CacheEntry))
                assert row is not None and row.ttl_seconds_used == entry.ttl_seconds_used
                assert row.freshness_class == "stable" and row.lexicon_version == "freshness-en-v1"
                row.created_at -= timedelta(seconds=3)

    client.portal.call(age_entry)
    response = client.post(
        "/v1/chat/completions", headers={**auth, "X-Gateway-Cache-TTL": "1"}, json=BODY
    )
    assert response.headers["X-Gateway-Cache"] == "miss"
