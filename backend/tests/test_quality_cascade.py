import asyncio
import random
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from conftest import TEST_KEY
from fastapi.testclient import TestClient
from sqlalchemy import select
from test_cache_http import enable, flush
from test_limits import client_of, limits
from test_routing_http import set_routing, tenant_id
from test_tenants import admin_headers, app_of

from app.core.auth import AuthContext
from app.core.config import Settings
from app.db.models import RequestCascadeStep, RequestLog
from app.providers.mock import MockProvider
from app.registry.models import Deployment, MockScript, ModelEntry, ModelRegistry
from app.routing.features import TIERS
from app.schemas.chat import ChatRequest
from app.services.accounting import RequestAccounting
from app.services.gateway import Gateway
from app.services.health import Health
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
        ("6", "shadow", "none", 1),
        ("5", "shadow", "none", 1),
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
        assert logs[0].routed_tier == "small" and logs[0].final_tier == "medium"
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
    assert result.headers["X-Gateway-Cascade"] == (
        "none" if outcome in ("explicit_model", "multiple_choices") else outcome
    )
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
    assert hit.headers["X-Gateway-Quality-Verdict"] == "accept"
    assert hit.headers["X-Gateway-Cascade"] == "none"
    assert hit.headers["X-Gateway-Cascade-Steps"] == "0"
    assert hit.json()["choices"][0]["message"]["content"] == "5"
    assert sum(p.requests for p in providers) == 2
    invalidated = client.post(
        "/admin/cache/invalidate",
        headers=admin_headers(client),
        json={"tenant_id": tenant_id(client), "scope": "request", "request": body()},
    )
    assert invalidated.status_code == 200, invalidated.text
    assert invalidated.json()["entries_removed"] >= 1


def test_unevaluated_profile_never_serves_cascade(client: TestClient, auth: dict[str, str]) -> None:
    providers = configure(client, [["6"], ["5"], ["5"]], cascade_mode="off")
    enable(client, "exact")
    state = app_of(client).state
    state.cache.settings.cache_lookup_timeout_ms = 2000
    initial = client.post("/v1/chat/completions", headers=auth, json=body())
    assert initial.json()["choices"][0]["message"]["content"] == "6"
    flush(client)
    path = f"/admin/tenants/{tenant_id(client)}/quality"
    client.patch(path, headers=admin_headers(client), json={"cascade_mode": "on"})
    qualified = client.post("/v1/chat/completions", headers=auth, json=body())
    assert qualified.headers["X-Gateway-Cache"] != "hit-exact"
    assert qualified.json()["choices"][0]["message"]["content"] == "5"
    flush(client)
    assert sum(p.requests for p in providers) == 3
    for changes in (
        {"on_uncertain": "escalate"},
        {"judge_mode": "uncertain", "judge_model": "quality-powerful"},
    ):
        assert client.patch(path, headers=admin_headers(client), json=changes).status_code == 200
        response = client.post("/v1/chat/completions", headers=auth, json=body())
        assert response.status_code == 200 and response.headers["X-Gateway-Cache"] != "hit-exact"
        flush(client)


def test_streaming_cache_still_reports_skip(client: TestClient, auth: dict[str, str]) -> None:
    providers = configure(client, [["5"], ["5"], ["5"]])
    enable(client, "exact")
    app_of(client).state.cache.settings.cache_lookup_timeout_ms = 2000
    payload = body(stream=True)
    first = client.post("/v1/chat/completions", headers=auth, json=payload)
    assert first.status_code == 200
    flush(client)
    second = client.post("/v1/chat/completions", headers=auth, json=payload)
    assert second.headers["X-Gateway-Cache"] == "hit-exact"
    assert second.headers["X-Gateway-Cascade"] == "skipped_streaming"
    assert second.headers["X-Gateway-Cascade-Steps"] == "0"
    assert sum(p.requests for p in providers) == 1


def test_empty_stream_is_monitored(client: TestClient, auth: dict[str, str]) -> None:
    configure(client, [[""], ["5"], ["5"]])
    result = client.post("/v1/chat/completions", headers=auth, json=body(stream=True))
    assert result.status_code == 200
    logged, _ = rows(client)
    assert logged[0].quality_source == "monitor" and logged[0].quality_verdict == "reject"


def test_policy_cache_and_rejected_final_not_stored(
    client: TestClient, auth: dict[str, str]
) -> None:
    providers = configure(client, [["5"], ["5"], ["5"]])
    enable(client, "exact")
    state = app_of(client).state
    state.cache.settings.cache_lookup_timeout_ms = 2000
    for policy in ("cost", "quality"):
        response = client.post(
            "/v1/chat/completions",
            headers={**auth, "X-Gateway-Route-Policy": policy, "X-Gateway-Route-Tier": "small"},
            json=body(),
        )
        assert response.status_code == 200 and response.headers["X-Gateway-Cache"] != "hit-exact"
        flush(client)
    assert sum(p.requests for p in providers) == 2
    providers[0].script = MockScript(outputs=["6"])
    providers[1].script = MockScript(outputs=["7"])
    wrong = body(messages=[{"role": "user", "content": "Calculate 2+2"}])
    for _ in range(2):
        response = client.post("/v1/chat/completions", headers=auth, json=wrong)
        assert response.status_code == 200 and response.headers["X-Gateway-Cache"] != "hit-exact"
        flush(client)
    assert providers[1].requests == 2


@pytest.mark.parametrize("blocked", [True, False])
def test_block_and_deadline(client: TestClient, auth: dict[str, str], blocked: bool) -> None:
    providers = configure(client, [["6"], ["5"], ["5"]])
    state = app_of(client).state
    if blocked:
        with patch.object(state.limits, "top_up", new=AsyncMock(return_value="rate_limited")):
            result = client.post("/v1/chat/completions", headers=auth, json=body())
        expected = "escalation_blocked"
    else:
        state.settings.request_deadline_seconds = 5
        state.gateway.health.states["quality-medium"] = Health(latency_ewma=10000)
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


@pytest.mark.parametrize("enforcement,expected", [("hard", 1), ("soft", 20)])
async def test_concurrent_budget_top_ups(
    limits: LimitService, enforcement: str, expected: int
) -> None:
    context = AuthContext(
        uuid4(),
        "quality",
        uuid4(),
        None,
        key_rpm=100,
        key_tpm=1000,
        tenant_rpm=100,
        tenant_tpm=1000,
        monthly_budget=Decimal(1),
        budget_enforcement=enforcement,
    )
    request = ChatRequest(**body(model="mock-echo"))
    with patch.object(limits, "estimate", return_value=(10, 40_000_000)):
        admitted = await limits.admit(context, request, "mock-echo", uuid4())
        results = await asyncio.gather(
            *(limits.top_up(admitted, request, "mock-echo") for _ in range(20))
        )
    assert results.count("ok") == expected
    assert admitted.tokens == (expected + 1) * 10
    keys = limits.budget_keys(context.tenant_id, admitted.period)
    assert await client_of(limits).hget(keys[0], "reserved") == str((expected + 1) * 40_000_000)
    await limits.finish(admitted, 5, Decimal("0.1"))
    assert await client_of(limits).hget(keys[0], "reserved") == "0"
    assert await client_of(limits).hget(keys[0], "spend") == "10000000"
    assert await client_of(limits).hlen(keys[1]) == 0


@pytest.mark.parametrize("fail_open", [True, False])
async def test_top_up_accounting_failure_follows_fail_mode(
    limits: LimitService, fail_open: bool
) -> None:
    from app.core.errors import GatewayError

    context = AuthContext(uuid4(), "quality", uuid4(), None, key_rpm=100, tenant_rpm=100)
    request = ChatRequest(**body(model="mock-echo"))
    admitted = await limits.admit(context, request, "mock-echo", uuid4())
    before = admitted.tokens
    limits.settings.redis_fail_open = fail_open
    expected = "skipped_redis_error" if fail_open else "accounting_unavailable"
    with patch.object(
        limits.redis,
        "script",
        new=AsyncMock(side_effect=GatewayError(503, "unavailable", "redis_unavailable")),
    ):
        assert await limits.top_up(admitted, request, "mock-echo") == expected
    assert admitted.tokens == before
    await limits.finish(admitted, 1, Decimal(0))
    admitted.rate_reserved = False
    assert await limits.top_up(admitted, request, "mock-echo") == expected
    assert admitted.unreserved_top_ups == (2 if fail_open else 0)
    counter = "top_up:skipped_redis_error" if fail_open else "top_up:blocked_redis_error"
    assert limits.counters[counter] == 2
    assert limits.counters["skipped_budget_accounting"] == (2 if fail_open else 0)


async def test_judge_minute_limit_is_atomic_sliding_window(limits: LimitService) -> None:
    key = limits.base(uuid4()) + ":judge"
    results = await asyncio.gather(
        *(limits.redis.script("judge_rate", [key], [3, str(uuid4()), "100"]) for _ in range(20))
    )
    assert results.count(1) == 3 and results.count(0) == 17
    assert await limits.redis.script("judge_rate", [key], [3, str(uuid4()), "159.99"]) == 0
    assert await limits.redis.script("judge_rate", [key], [3, str(uuid4()), "160"]) == 1


@pytest.mark.parametrize("fail_open", [True, False])
def test_top_up_redis_error_headers_and_rows(
    client: TestClient, auth: dict[str, str], fail_open: bool
) -> None:
    configure(client, [["6"], ["5"], ["5"]])
    assert (
        client.put(
            f"/admin/tenants/{tenant_id(client)}/rate-limits",
            headers=admin_headers(client),
            json={"rpm_limit": 1000, "tpm_limit": 100000},
        ).status_code
        == 200
    )
    state = app_of(client).state
    state.settings.redis_fail_open = fail_open
    # Admission remains healthy; only the top-up fails.
    script = state.redis.script

    async def failed_top_up(name: str, keys: list[str], args: list[str | int]) -> object:
        if name == "top_up":
            return None
        return await script(name, keys, args)

    with patch.object(state.redis, "script", new=failed_top_up):
        response = client.post("/v1/chat/completions", headers=auth, json=body())
    expected = "escalated_unreserved" if fail_open else "escalation_blocked"
    assert response.status_code == 200
    assert response.headers["X-Gateway-Cascade"] == expected
    logs, steps = rows(client)
    assert logs[-1].cascade_outcome == expected
    assert (
        "redis_error" in steps[0].reason
        if fail_open
        else "accounting_unavailable" in steps[0].reason
    )


def test_many_cascades_reconcile(client: TestClient, auth: dict[str, str]) -> None:
    rng = random.Random(42)
    outputs = [rng.choice(["5", "6"]) for _ in range(60)]
    providers = configure(client, [outputs, ["5"], ["5"]])
    providers[0].script = MockScript(outputs=outputs, latency_ms=1, random_latency_ms=1)
    identity = tenant_id(client)
    headers = admin_headers(client)
    assert (
        client.put(
            f"/admin/tenants/{identity}/rate-limits",
            headers=headers,
            json={"rpm_limit": 1000, "tpm_limit": 100000},
        ).status_code
        == 200
    )
    assert (
        client.put(
            f"/admin/tenants/{identity}/budget",
            headers=headers,
            json={"monthly_budget": "1", "enforcement": "hard"},
        ).status_code
        == 200
    )
    state = app_of(client).state

    async def execute() -> None:
        context = await state.authenticator.authenticate(TEST_KEY)
        gate = asyncio.Semaphore(20)

        async def one() -> None:
            async with gate:
                request = ChatRequest(**body())
                accounting = RequestAccounting(state.usage_logger, context, uuid4(), request)
                response = await state.gateway.complete(
                    request, context=context, accounting=accounting
                )
                assert response.choices[0].message.content == "5"
                assert accounting.admission is not None
                assert (
                    await state.redis.client.get(state.limits.rate_keys(accounting.admission)[4])
                    is None
                )

        await asyncio.gather(*(one() for _ in outputs))
        await state.usage_logger.flush()

    assert client.portal is not None
    client.portal.call(execute)
    logged, _ = rows(client)
    assert len(logged) == len(outputs)
    assert providers[1].requests == outputs.count("6")
    assert sum(row.total_tokens for row in logged) == sum(
        row.prompt_tokens + row.completion_tokens for row in logged
    )
