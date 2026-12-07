import asyncio
import random
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from app.registry.models import Deployment, ModelEntry, ModelRegistry
from app.services.balancing import (
    BalancingStrategy,
    LatencyEWMA,
    LeastInflight,
    WeightedRandom,
    WeightedRoundRobin,
)
from app.services.health import HealthConfig, InMemoryHealthStore, Outcome


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def routes() -> list[Deployment]:
    return [
        Deployment(id=str(i), provider="mock", upstream_model="echo", weight=w)
        for i, w in enumerate([3, 2, 1])
    ]


def snapshots() -> dict[str, dict[str, Any]]:
    return {str(i): {"in_flight": 0, "latency_ewma_ms": None} for i in range(3)}


def test_weighted_strategies() -> None:
    strategies: list[BalancingStrategy] = [WeightedRoundRobin(), WeightedRandom(random.Random(11))]
    for strategy in strategies:
        counts = [0, 0, 0]
        for _ in range(12000):
            counts[int(strategy.order(routes(), snapshots())[0].id)] += 1
        assert all(
            abs(got / 12000 - expected) < 0.02
            for got, expected in zip(counts, [0.5, 1 / 3, 1 / 6], strict=True)
        )
    a, b = WeightedRoundRobin(), WeightedRoundRobin()
    assert [a.order(routes(), {})[0].id for _ in range(12)] == [
        b.order(routes(), {})[0].id for _ in range(12)
    ]
    assert a.order([], {}) == []


def test_p2c_and_ewma() -> None:
    h = snapshots()
    h["0"]["in_flight"] = 100
    strategy = LeastInflight(random.Random(4))
    assert all(strategy.order(routes(), h)[0].id != "0" for _ in range(100))
    ewma = LatencyEWMA(random.Random(3), exploration=0)
    h["0"]["latency_ewma_ms"], h["1"]["latency_ewma_ms"] = 1, 100
    assert ewma.order(routes(), h)[0].id == "2"
    h["2"]["latency_ewma_ms"] = 50
    assert ewma.order(routes(), h)[0].id == "0"
    explore = LatencyEWMA(random.Random(2), exploration=1)
    assert {explore.order(routes(), h)[0].id for _ in range(100)} == {"0", "1", "2"}
    assert explore.order([], h) == []


async def record(store: InMemoryHealthStore, outcome: Outcome, *, force: bool = False) -> None:
    lease = await store.acquire("a", None, force=force)
    assert lease is not None
    await store.release(lease, outcome)


async def test_state_machine_backoff_and_reset() -> None:
    clock = Clock()
    store = InMemoryHealthStore(
        HealthConfig(
            consecutive_failures=2,
            cooldown_seconds=2,
            max_cooldown_seconds=5,
            healthy_reset_seconds=10,
        ),
        clock,
    )
    await record(store, Outcome(error="provider_unavailable"))
    await record(store, Outcome(error="provider_timeout"))
    assert (await store.snapshot("a"))["circuit_state"] == "OPEN"
    assert await store.acquire("a", None) is None
    clock.now = 2
    await record(store, Outcome(error="provider_error"))
    assert (await store.snapshot("a"))["time_until_next_state_change"] == 4
    clock.now = 6
    await record(store, Outcome(latency_ms=10))
    assert (await store.snapshot("a"))["circuit_state"] == "HALF_OPEN"
    await record(store, Outcome(latency_ms=20, ttft_ms=5, bytes=5, chunks=1))
    h = await store.snapshot("a")
    assert h["circuit_state"] == "CLOSED"
    assert h["latency_ewma_ms"] == 9
    clock.now += 11
    await record(store, Outcome())
    await record(store, Outcome(error="provider_error"))
    await record(store, Outcome(error="provider_error"))
    assert (await store.snapshot("a"))["time_until_next_state_change"] == 2
    await record(store, Outcome(error="provider_error"), force=True)
    await record(store, Outcome(error="provider_error"), force=True)
    assert (await store.snapshot("a"))["time_until_next_state_change"] == 5


@pytest.mark.parametrize(
    "error",
    ["provider_bad_request", "context_window_exceeded", "client_disconnected", "internal_error"],
)
async def test_non_failures(error: str) -> None:
    store = InMemoryHealthStore(HealthConfig(consecutive_failures=1))
    for _ in range(20):
        await record(store, Outcome(error=error))
    h = await store.snapshot("a")
    assert h["circuit_state"] == "CLOSED"
    assert h["recent_failures"] == h["in_flight"] == 0


async def test_special_errors_and_window() -> None:
    clock = Clock()
    store = InMemoryHealthStore(
        HealthConfig(consecutive_failures=99, minimum_requests=4, window_size=4), clock
    )
    for error in [None, "provider_error", None, "provider_timeout"]:
        await record(store, Outcome(error=error))
    assert (await store.snapshot("a"))["circuit_state"] == "OPEN"
    await store.override("a", "reset-circuit")
    await record(store, Outcome(error="provider_rate_limited", retry_after=200))
    h = await store.snapshot("a")
    assert h["recent_failures"] == h["consecutive_failures"] == 0
    assert h["time_until_next_state_change"] == 30
    await store.override("a", "enable")
    await record(store, Outcome(error="provider_rate_limited"))
    assert (await store.snapshot("a"))["time_until_next_state_change"] == 1
    await store.override("a", "enable")
    await record(store, Outcome(error="provider_auth_error"))
    assert (await store.snapshot("a"))["time_until_next_state_change"] == 300
    await store.override("a", "disable")
    assert await store.acquire("a", None, force=True) is None
    await store.override("a", "enable")
    with pytest.raises(ValueError):
        await store.override("a", "invalid")
    lease = await store.acquire("a", 1)
    assert lease
    assert await store.acquire("a", 1) is None
    await store.override("a", "reset-circuit")
    await store.release(lease, Outcome(error="provider_error"))
    assert (await store.snapshot("a"))["circuit_state"] == "CLOSED"


async def test_probe_concurrency() -> None:
    clock = Clock()
    store = InMemoryHealthStore(HealthConfig(consecutive_failures=1), clock)
    await record(store, Outcome(error="provider_error"))
    clock.now = 10
    leases = await asyncio.gather(*(store.acquire("a", None) for _ in range(500)))
    admitted = [lease for lease in leases if lease]
    assert len(admitted) == 1
    await store.release(admitted[0], Outcome())
    await record(store, Outcome())
    assert (await store.snapshot("a"))["in_flight"] == 0
    disabled = InMemoryHealthStore(HealthConfig(enabled=False, consecutive_failures=1))
    await record(disabled, Outcome(error="provider_error"))
    await record(disabled, Outcome(error="provider_auth_error"))
    assert (await disabled.snapshot("a"))["circuit_state"] == "CLOSED"


def test_registry_deployments() -> None:
    model = ModelEntry(
        name="a",
        provider="mock",
        upstream_model="echo",
        input_price_per_1m=Decimal(1),
        output_price_per_1m=Decimal(2),
        tier="small",
        context_window=100,
        enabled=True,
    )
    assert model.routes()[0].id == "a"
    d = Deployment(
        id="d", provider="mock", upstream_model="other", input_price_per_million=Decimal(3)
    )
    assert model.target(d).input_price_per_1m == 3
    assert model.target(d).output_price_per_1m == 2
    for update in [
        {"deployments": [d, d]},
        {"deployments": [d.model_copy(update={"enabled": False})]},
    ]:
        with pytest.raises(ValidationError):
            ModelRegistry(models=[model.model_copy(update=update)])
    invalids: list[dict[str, Any]] = [
        {"weight": 0},
        {"api_key_env": "bad-name"},
        {"id": "bad/id"},
        {"provider": "openai"},
        {"provider": "openai", "api_key_env": "KEY", "mock": {}},
    ]
    for invalid in invalids:
        with pytest.raises(ValidationError):
            Deployment.model_validate(
                {"id": "x", "provider": "mock", "upstream_model": "x", **invalid}
            )


async def test_selector_filters_and_limits() -> None:
    from app.schemas.chat import ChatRequest
    from app.services.balancing import BalancedSelector

    model = ModelEntry(
        name="a",
        deployments=routes(),
        input_price_per_1m=Decimal(0),
        output_price_per_1m=Decimal(0),
        tier="small",
        context_window=100,
        enabled=True,
        balancing="weighted_round_robin",
    )
    registry = ModelRegistry(models=[model])
    store = InMemoryHealthStore(HealthConfig(consecutive_failures=1))
    selector = BalancedSelector(registry, store, {"0", "1", "2"}, rng=random.Random(1))
    chat = ChatRequest.model_validate(
        {"model": "a", "messages": [{"role": "user", "content": "hello"}]}
    )
    assert len(await selector.select(chat, model)) == 3
    await store.override("0", "disable")
    selector.available.remove("1")
    assert [t.deployment_id for t in await selector.select(chat, model)] == ["2"]
    selector.available.add("1")
    lease = await store.acquire("1", None)
    assert lease
    await store.release(lease, Outcome(error="provider_error"))
    assert [t.deployment_id for t in await selector.select(chat, model)] == ["2", "1"]
    disabled = model.model_copy(update={"enabled": False})
    assert await selector.select(chat, disabled) == []
    limited = model.model_copy(
        update={"deployments": [routes()[2].model_copy(update={"max_concurrency": 1})]}
    )
    lease = await store.acquire("2", 1)
    assert lease
    assert len(await selector.select(chat, limited)) == 1  # retained only for last-resort admission
    await store.release(lease, Outcome())


async def test_mock_scripts_no_real_sleep() -> None:
    from app.providers.base import ProviderRequest
    from app.providers.errors import ProviderRateLimited, ProviderUnavailable
    from app.providers.mock import MockProvider
    from app.registry.models import MockScript
    from app.schemas.chat import ChatRequest

    clock = Clock()
    sleeps: list[float] = []

    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock.now += seconds

    request = ProviderRequest(
        ChatRequest.model_validate({"model": "a", "messages": [{"role": "user", "content": "hi"}]}),
        "echo",
    )
    provider = MockProvider(
        script=MockScript(
            latency_ms=10, random_latency_ms=10, healthy_requests=1, unavailable_seconds=2, seed=1
        ),
        clock=clock,
        sleep=sleep,
    )
    await provider.complete(request)
    with pytest.raises(ProviderUnavailable):
        await provider.complete(request)
    clock.now += 2
    await provider.complete(request)
    assert len(sleeps) == 6
    assert 0.01 <= sleeps[1] <= 0.02
    limited = MockProvider(script=MockScript(retry_after=12), sleep=sleep)
    with pytest.raises(ProviderRateLimited) as caught:
        await limited.complete(request)
    assert caught.value.retry_after == 12
    async_provider = MockProvider(script=MockScript(), sleep=sleep)
    assert [c async for c in async_provider.stream(request)]


async def test_deployment_credentials_and_shared_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from app.core.config import Settings
    from app.providers.compatible import CompatibleProvider
    from app.providers.registry import build_providers

    ds = [
        Deployment(
            id="east",
            provider="openai",
            upstream_model="a",
            api_key_env="EAST_KEY",
            base_url="https://east.example/v1",
        ),
        Deployment(id="west", provider="openai", upstream_model="b", api_key_env="WEST_KEY"),
        Deployment(id="absent", provider="groq", upstream_model="c", api_key_env="ABSENT_KEY"),
    ]
    monkeypatch.setenv("EAST_KEY", "east-secret")
    monkeypatch.setenv("WEST_KEY", "west-secret")
    monkeypatch.delenv("ABSENT_KEY", raising=False)
    model = ModelEntry(
        name="pool",
        deployments=ds,
        input_price_per_1m=Decimal(0),
        output_price_per_1m=Decimal(0),
        tier="small",
        context_window=100,
        enabled=True,
    )
    registry = ModelRegistry(models=[model])
    async with httpx.AsyncClient() as client:
        providers = build_providers(Settings(), client, registry)
        east, west = providers["deployment:east"], providers["deployment:west"]
        assert isinstance(east, CompatibleProvider) and isinstance(west, CompatibleProvider)
        assert east.client is west.client is client
        assert east.headers != west.headers
        assert east.url == "https://east.example/v1/chat/completions"
        assert "deployment:absent" not in providers
        mock_model = model.model_copy(update={"deployments": routes()})
        assert (
            build_providers(
                Settings(
                    mock_enabled=False, openai_api_key=None, groq_api_key=None, gemini_api_key=None
                ),
                client,
                ModelRegistry(models=[mock_model]),
            )
            == {}
        )


def test_registry_required_legacy_fields() -> None:
    with pytest.raises(ValidationError):
        ModelEntry.model_validate(
            {
                "name": "x",
                "input_price_per_1m": 0,
                "output_price_per_1m": 0,
                "tier": "small",
                "context_window": 100,
                "enabled": True,
            }
        )


async def test_late_concurrent_probe_failure_and_manual_reset() -> None:
    clock = Clock()
    store = InMemoryHealthStore(HealthConfig(consecutive_failures=1, probe_concurrency=3), clock)
    await record(store, Outcome(error="provider_error"))
    clock.now = 10
    probes = [await store.acquire("a", None) for _ in range(3)]
    assert all(probes)
    for probe in probes[:2]:
        assert probe
        await store.release(probe, Outcome())
    assert (await store.snapshot("a"))["circuit_state"] == "CLOSED"
    probe = probes[2]
    assert probe
    await store.release(probe, Outcome(error="provider_error"))
    assert (await store.snapshot("a"))["circuit_state"] == "OPEN"
    clock.now = 30
    probe = await store.acquire("a", None)
    assert probe
    await store.override("a", "reset-circuit")
    await store.release(probe, Outcome(error="provider_error"))
    assert (await store.snapshot("a"))["circuit_state"] == "CLOSED"


async def test_rate_limit_does_not_grow_hard_failure_backoff() -> None:
    clock = Clock()
    store = InMemoryHealthStore(HealthConfig(consecutive_failures=1), clock)
    await record(store, Outcome(error="provider_rate_limited"))
    clock.now = 1
    await record(store, Outcome(error="provider_error"))
    assert (await store.snapshot("a"))["time_until_next_state_change"] == 10
