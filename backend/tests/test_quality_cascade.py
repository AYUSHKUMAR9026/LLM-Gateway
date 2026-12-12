import asyncio
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_cache_http import enable, flush
from test_limits import limits
from test_routing_http import set_routing, tenant_id
from test_tenants import admin_headers, app_of

from app.core.auth import AuthContext
from app.core.config import Settings
from app.db.models import RequestCascadeStep, RequestLog
from app.providers.mock import MockProvider
from app.registry.models import Deployment, MockScript, ModelEntry, ModelRegistry
from app.routing.features import TIERS
from app.schemas.chat import ChatRequest
from app.services.gateway import Gateway
from app.services.limits import LimitService

__all__ = ["limits"]


@pytest.fixture(autouse=True)
def quality_io(settings: Settings) -> None:
    # Integration assertions test admission outcomes, not local Windows socket timing.
    settings.redis_command_timeout = 1
    settings.redis_connect_timeout = 1
    settings.cache_command_timeout = 1


def configure(client: TestClient, outputs: list[list[str]], **quality: Any) -> list[MockProvider]:
    state = app_of(client).state
    state.settings.redis_command_timeout = 1
    state.redis.blocked_until = 0
    state.redis.errors = 0
    tiers = TIERS
    models = ModelRegistry(
        models=[
            ModelEntry(
                name="quality-" + tier,
                provider="mock",
                upstream_model=tier,
                tier=tier,
                input_price_per_1m=Decimal(i + 1),
                output_price_per_1m=Decimal(i + 1),
                context_window=32000,
                supports_tools=True,
                enabled=True,
                supports_json_mode=True,
                deployments=[
                    Deployment(id="quality-" + tier, provider="mock", upstream_model=tier)
                ],
            )
            for i, tier in enumerate(tiers)
        ]
    )
    providers = [MockProvider(script=MockScript(outputs=value)) for value in outputs]
    service = Gateway(
        models,
        {
            "deployment:quality-" + tier: provider
            for tier, provider in zip(tiers, providers, strict=True)
        },
        state.settings,
    )
    service.limits = state.limits
    state.limits.models = models
    service.cache = state.cache
    state.gateway = service
    state.usage_logger.quality.judge = service.monitor_judge
    set_routing(client, mode="on")
    response = client.patch(
        f"/admin/tenants/{tenant_id(client)}/quality",
        headers=admin_headers(client),
        json={"cascade_mode": "on", **quality},
    )
    assert response.status_code == 200, response.text
    return providers


def body(**updates: Any) -> dict[str, Any]:
    return {
        "model": "auto",
        "messages": [{"role": "user", "content": "Calculate 2+3"}],
        "temperature": 0,
        "max_tokens": 100,
        **updates,
    }


def rows(client: TestClient) -> tuple[list[RequestLog], list[RequestCascadeStep]]:
    flush(client)

    async def read() -> tuple[list[RequestLog], list[RequestCascadeStep]]:
        async with app_of(client).state.database.sessions() as session:
            return list(
                await session.scalars(select(RequestLog).order_by(RequestLog.created_at))
            ), list(
                await session.scalars(
                    select(RequestCascadeStep).order_by(RequestCascadeStep.step_number)
                )
            )

    assert client.portal is not None
    return client.portal.call(read)


@pytest.mark.parametrize(
    "first,mode,outcome,count",
    [
        ("5", "on", "accepted", 1),
        ("6", "on", "escalated", 2),
        ("", "on", "escalated", 2),
        ("loop " * 100, "on", "escalated", 2),
        ("6", "shadow", "accepted", 1),
        ("6", "off", "disabled", 1),
    ],
)
def test_cascade_outputs(
    client: TestClient, auth: dict[str, str], first: str, mode: str, outcome: str, count: int
) -> None:
    providers = configure(client, [[first], ["5"], ["5"]], cascade_mode=mode)
    response = client.post("/v1/chat/completions", headers=auth, json=body())
    assert response.status_code == 200, response.text
    assert response.headers["X-Gateway-Cascade"] == outcome
    assert sum(p.requests for p in providers) == count
    logs, steps = rows(client)
    assert len(logs) == 1
    if mode != "off":
        assert len(steps) == count
        assert logs[0].cost == sum(s.cost for s in steps)
        assert logs[0].cost_final_step is not None
        assert logs[0].cost_cascade_overhead is not None
        assert logs[0].cost == logs[0].cost_final_step + logs[0].cost_cascade_overhead
        assert response.json()["usage"]["total_tokens"] == steps[-1].tokens
    else:
        assert logs[0].quality_source == "monitor"
    if count == 2:
        assert response.headers["X-Gateway-Route-Tier"] == "medium"
        assert response.headers["X-Gateway-Quality-Verdict"] == "reject"
        assert response.json()["choices"][0]["message"]["content"] == "5"


@pytest.mark.parametrize("maximum,count", [(0, 1), (1, 2), (2, 3)])
def test_maximum(client: TestClient, auth: dict[str, str], maximum: int, count: int) -> None:
    providers = configure(client, [["6"], ["7"], ["5"]], cascade_max_escalations=maximum)
    result = client.post("/v1/chat/completions", headers=auth, json=body())
    assert result.status_code == 200, result.text
    assert sum(p.requests for p in providers) == count
    _, steps = rows(client)
    assert len(steps) == count
    assert steps[-1].decision in ("accept", "final")


@pytest.mark.parametrize(
    "extra,headers,outcome",
    [
        ({"stream": True}, {}, "skipped_streaming"),
        ({"tools": [{"type": "function", "function": {"name": "test"}}]}, {}, "skipped_tools"),
        ({}, {"X-Gateway-Cascade-Control": "off"}, "disabled"),
        ({"n": 2}, {}, "multiple_choices"),
        ({"model": "quality-small"}, {}, "explicit_model"),
    ],
)
def test_skips(
    client: TestClient,
    auth: dict[str, str],
    extra: dict[str, Any],
    headers: dict[str, str],
    outcome: str,
) -> None:
    providers = configure(client, [["6"], ["5"], ["5"]])
    result = client.post("/v1/chat/completions", headers={**auth, **headers}, json=body(**extra))
    assert result.status_code == 200, result.text
    assert result.headers["X-Gateway-Cascade"] == outcome
    assert sum(p.requests for p in providers) == 1
    logs, steps = rows(client)
    assert not steps and logs[0].quality_source == "monitor"


def test_final_cache_and_skip_evaluation(client: TestClient, auth: dict[str, str]) -> None:
    providers = configure(client, [["6"], ["5"], ["5"]])
    enable(client, "exact")
    state = app_of(client).state
    state.cache.settings.cache_command_timeout = 1
    state.cache.settings.cache_lookup_timeout_ms = 2000
    response = client.post("/v1/chat/completions", headers=auth, json=body())
    assert response.headers["X-Gateway-Cascade"] == "escalated"
    flush(client)
    with patch.object(
        state.gateway.cascades.evaluator, "evaluate", side_effect=AssertionError("cache evaluated")
    ):
        hit = client.post("/v1/chat/completions", headers=auth, json=body())
    assert hit.status_code == 200, hit.text
    assert hit.headers["X-Gateway-Cache"] == "hit-exact"
    assert hit.headers["X-Gateway-Route-Tier"] == "medium"
    assert hit.headers["X-Gateway-Quality-Verdict"] == "reject"
    assert hit.json()["choices"][0]["message"]["content"] == "5"
    assert sum(p.requests for p in providers) == 2


@pytest.mark.parametrize("blocked", [True, False])
def test_block_and_deadline(client: TestClient, auth: dict[str, str], blocked: bool) -> None:
    providers = configure(client, [["6"], ["5"], ["5"]])
    state = app_of(client).state
    if blocked:
        with patch.object(state.limits, "top_up", new=AsyncMock(return_value="rate_limited")):
            result = client.post("/v1/chat/completions", headers=auth, json=body())
        expected = "escalation_blocked"
    else:
        state.settings.request_deadline_seconds = 0.05
        result = client.post("/v1/chat/completions", headers=auth, json=body())
        expected = "escalation_skipped_deadline"
    assert result.status_code == 200, result.text
    assert result.headers["X-Gateway-Cascade"] == expected
    assert sum(p.requests for p in providers) == 1


async def test_atomic_top_up_and_settlement(limits: LimitService) -> None:
    context = AuthContext(
        uuid4(),
        "quality",
        uuid4(),
        None,
        key_rpm=100,
        key_tpm=1000,
        tenant_rpm=100,
        tenant_tpm=1000,
    )
    request = ChatRequest(**body(model="mock-echo"))
    admitted = await limits.admit(context, request, "mock-echo", uuid4())
    initial = admitted.tokens
    assert await limits.top_up(admitted, request, "mock-echo") == "ok"
    assert admitted.tokens == initial * 2
    assert int(await limits.redis.client.get(limits.rate_keys(admitted)[4])) == admitted.tokens
    await limits.finish(admitted, 20, Decimal(0))
    assert await limits.redis.client.get(limits.rate_keys(admitted)[4]) is None
    assert await limits.top_up(admitted, request, "mock-echo") == "expired"


async def test_concurrent_top_up_rate_refusals(limits: LimitService) -> None:
    context = AuthContext(
        uuid4(),
        "quality",
        uuid4(),
        None,
        key_rpm=5,
        key_tpm=100000,
        tenant_rpm=5,
        tenant_tpm=100000,
    )
    request = ChatRequest(**body(model="mock-echo"))
    admitted = await limits.admit(context, request, "mock-echo", uuid4())
    results = await asyncio.gather(
        *(limits.top_up(admitted, request, "mock-echo") for _ in range(20))
    )
    assert results.count("ok") == 4 and results.count("rate_limited") == 16
    assert int(await limits.redis.client.get(limits.rate_keys(admitted)[4])) == admitted.tokens
    await limits.finish(admitted, 20, Decimal(0))
