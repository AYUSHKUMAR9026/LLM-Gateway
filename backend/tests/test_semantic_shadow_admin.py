import logging
from decimal import Decimal
from typing import Any, cast
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.applications import Starlette
from test_cache_http import BODY, cache_hit_io_budget, enable, flush

from app.db.models import RequestLog
from app.services.cache import CacheService
from app.services.calibration import CALIBRATION, warn_mismatch

__all__ = ["cache_hit_io_budget"]


def test_calibration_admin_and_force_audit(client: TestClient) -> None:
    app = cast(Starlette, client.app)
    headers = {"Authorization": "Bearer " + app.state.settings.admin_token.get_secret_value()}
    assert client.get("/admin/cache/calibration").status_code == 401
    response = client.get("/admin/cache/calibration", headers=headers)
    assert response.status_code == 200
    assert response.json()["guard_version"] == CALIBRATION["guard_version"]
    tenant = client.get("/admin/tenants", headers=headers).json()["data"][0]["id"]
    path = f"/admin/tenants/{tenant}/cache"
    below = float(CALIBRATION["accept_threshold"]) - 0.01
    rejected = client.patch(path, headers=headers, json={"threshold": below})
    assert rejected.status_code == 400
    assert "force=true" in rejected.text
    with patch.object(logging.getLogger("gateway"), "warning") as warning:
        accepted = client.patch(path, headers=headers, json={"threshold": below, "force": True})
        assert accepted.status_code == 200
        assert "below calibrated" in accepted.headers["Warning"]
        audit = [
            call
            for call in warning.call_args_list
            if call.args[0] == "tenant_cache_threshold_forced"
        ]
        assert len(audit) == 1
        assert audit[0].kwargs["extra"]["tenant_id"] == tenant
        assert audit[0].kwargs["extra"]["threshold"] == str(below)
    assert client.patch(path, headers=headers, json={"threshold": None}).status_code == 200
    assert client.patch(path, headers=headers, json={"mode": "semantic_shadow"}).status_code == 200


def test_calibration_mismatch_warning() -> None:
    with patch.object(logging.getLogger("gateway"), "warning") as warning:
        warn_mismatch(str(CALIBRATION["embedding_model"]), str(CALIBRATION["guard_version"]))
        warning.assert_not_called()
        warn_mismatch("different-model", str(CALIBRATION["guard_version"]))
        warn_mismatch(str(CALIBRATION["embedding_model"]), "different-lexicon")
        assert warning.call_count == 2


def test_shadow_records_but_never_serves(
    client: TestClient, auth: dict[str, str], cache_hit_io_budget: None
) -> None:
    enable(client, "semantic_shadow")
    app = cast(Starlette, client.app)
    cache: CacheService = app.state.cache
    registry = app.state.gateway.models
    registry.models[0] = registry.models[0].model_copy(
        update={"input_price_per_1m": Decimal("1"), "output_price_per_1m": Decimal("2")}
    )
    with patch.object(cache.raw_embedder, "embed", new=AsyncMock(return_value=[1.0] + [0.0] * 383)):
        for prompt in (
            "Explain account recovery",
            "Describe account recovery",
            "Explain account recovery",
            "Implement account recovery",
        ):
            response = client.post(
                "/v1/chat/completions",
                headers=auth,
                json={**BODY, "messages": [{"role": "user", "content": prompt}]},
            )
            assert response.status_code == 200
            assert response.headers["X-Gateway-Cache"] == "miss"
            assert response.json()["choices"][0]["message"]["content"] == "Mock response: " + prompt
            flush(client)

    async def read() -> list[RequestLog]:
        async with app.state.database.sessions() as session:
            return list(await session.scalars(select(RequestLog).order_by(RequestLog.created_at)))

    assert client.portal is not None
    rows = client.portal.call(read)
    assert [row.shadow_outcome for row in rows] == [
        "no_candidate",
        "would_hit",
        "would_hit",
        "would_reject:guard_rejected:guard_task",
    ]
    assert all(
        row.attempts == 1 and row.total_tokens > 0 and row.saved_cost is None for row in rows
    )
    assert all(row.shadow_entry_id is not None for row in rows[1:])
    assert rows[1].shadow_saved_cost is not None and rows[1].shadow_saved_cost > 0
    headers = {"Authorization": "Bearer " + app.state.settings.admin_token.get_secret_value()}
    stats = client.get("/admin/cache/stats", headers=headers).json()["shadow"]
    assert stats["would_hits"] == 2 and stats["evaluated"] == 4
    assert stats["would_hit_rate"] == 0.5


def test_shadow_multiturn_never_serves_exact(client: TestClient, auth: dict[str, str]) -> None:
    enable(client, "semantic_shadow")
    body: dict[str, Any] = {
        **BODY,
        "messages": [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi"},
            {"role": "user", "content": "Explain account recovery"},
        ],
    }
    for _ in range(2):
        response = client.post("/v1/chat/completions", headers=auth, json=body)
        assert response.status_code == 200 and response.headers["X-Gateway-Cache"] == "miss"
        flush(client)
