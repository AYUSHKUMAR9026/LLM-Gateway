from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from app.core.auth import AuthContext
from app.core.errors import GatewayError
from app.registry.models import ModelEntry, ModelRegistry
from app.routing.features import (
    CONFIG,
    TIERS,
    adaptive_complexity,
    extract,
    load_config,
    sparse_features,
)
from app.routing.reasoning import effective_effort
from app.routing.router import Router
from app.schemas.chat import ChatRequest


def registry() -> ModelRegistry:
    return ModelRegistry(
        models=[
            ModelEntry(
                name=t,
                provider="mock",
                upstream_model=t,
                tier=t,
                context_window=32000,
                enabled=True,
                input_price_per_1m=Decimal(i),
                output_price_per_1m=Decimal(i),
                supports_tools=i > 0,
                supports_json_mode=i > 0,
            )
            for i, t in enumerate(TIERS)
        ]
    )


def context() -> AuthContext:
    return AuthContext(uuid4(), "test", uuid4(), None)


def chat(text: str, **kwargs: object) -> ChatRequest:
    return ChatRequest.model_validate(
        {"model": "auto", "messages": [{"role": "user", "content": text}], **kwargs}
    )


@pytest.mark.parametrize("policy", ["cost", "balanced", "quality"])
@pytest.mark.parametrize(
    "task",
    [
        "classify sentiment",
        "extract fields",
        "summarize",
        "translate",
        "hello",
        "implement program",
        "debug traceback",
        "solve equation",
        "write a poem",
        "analyze compare",
    ],
)
@pytest.mark.parametrize("variant", range(20))
def test_rules_table(policy: str, task: str, variant: int, monkeypatch: pytest.MonkeyPatch) -> None:
    # Rule determinism is independent of OS scheduling and the separately tested deadline.
    monkeypatch.setattr("app.routing.router.time.perf_counter_ns", lambda: 0)
    router = Router(registry())
    request = chat(f"{task} example {variant}")
    a = router.decide(request, context(), policy)
    b = router.decide(request, context(), policy)
    assert a.model_dump(exclude={"latency_us"}) == b.model_dump(exclude={"latency_us"})
    assert a.policy == policy
    assert any(r.startswith("task_") for r in a.reason_codes)


def test_filters_hints_allowlist() -> None:
    router = Router(registry())
    assert router.decide(chat("hi", tools=[{}]), context()).routed_tier == "medium"
    assert (
        router.decide(chat("hi", response_format={"type": "json_object"}), context()).routed_tier
        == "medium"
    )
    assert router.decide(chat("hi"), context(), tier_hint="powerful").overridden_by == "header"
    limited = replace(context(), allowed_models=("medium",))
    assert router.decide(chat("hi"), limited, tier_hint="small").routed_model == "medium"
    assert "hint_ignored_tier" in router.decide(chat("hi"), limited, tier_hint="small").reason_codes
    with pytest.raises(GatewayError, match="context_window"):
        router.decide(chat("hi", max_tokens=40000), context())
    with pytest.raises(GatewayError):
        router.decide(chat("hi", tools=[{}]), replace(context(), allowed_models=("small",)))
    assert "hint_ignored_policy" in router.decide(chat("hi"), context(), "bad").reason_codes
    assert (
        router.decide(chat("hi"), context(), tier_hint="bad").headers()["X-Gateway-Route-Hint"]
        == "ignored"
    )


def test_fail_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    router = Router(registry())

    def fail(_: ChatRequest) -> None:
        raise RuntimeError("fixture")

    monkeypatch.setattr("app.routing.router.extract", fail)
    result = router.decide(chat("hi"), context())
    assert result.routed_tier == "powerful"
    assert result.reason_codes == ["fallback_default"]
    assert router.failures == 1


def test_sparse_features() -> None:
    features = extract(chat("solve code ``` def hello() return 2; why?"))
    assert features.engineered["code"] == 1
    assert sparse_features(features) == sparse_features(features)
    assert len(sparse_features(features)) < CONFIG.hashing_dimension
    assert Router(registry(), Path("missing.json")).artifact is None


def test_fail_safe_timeout_and_ml_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    router = Router(registry())
    router.artifact = None
    assert (
        "ml_fallback_rules"
        in router.decide(chat("hi"), replace(context(), routing_engine="ml")).reason_codes
    )
    clock = iter([0, 30_000_000, 31_000_000])
    monkeypatch.setattr("app.routing.router.time.perf_counter_ns", lambda: next(clock))
    assert router.decide(chat("hello"), context()).reason_codes == ["fallback_default"]


def test_capability_filter_does_not_downgrade() -> None:
    models = registry()
    models.models[-1] = models.models[-1].model_copy(update={"context_window": 10})
    with pytest.raises(GatewayError, match="at or above"):
        Router(models).decide(
            chat("solve algorithm step by step", max_tokens=4096), context(), "quality"
        )
    models.models[0] = models.models[0].model_copy(update={"name": "auto"})
    with pytest.raises(ValueError, match="reserved"):
        ModelRegistry.model_validate(models.model_dump())


def test_two_configured_tiers_map_to_available_ceiling() -> None:
    models = registry()
    models.models.pop()
    decision = Router(models).decide(
        chat("solve algorithm step by step", max_tokens=4096), context(), "quality"
    )
    assert decision.routed_tier == "medium"
    assert "available_tier_ceiling" in decision.reason_codes


def test_missing_rule_data_uses_quality_safe_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, available = load_config(tmp_path / "missing.json")
    assert not available and config.policy_version == "routing-policy-unavailable"
    router = Router(registry())
    monkeypatch.setattr("app.routing.features.DATA_AVAILABLE", False)
    result = router.decide(chat("hello"), context())
    assert result.routed_tier == "powerful" and result.reason_codes == ["fallback_default"]


@pytest.mark.parametrize(
    "prompt,tier,effort",
    [
        ("What is 2+2?", "small", "low"),
        ("What is binary search?", "small", "low"),
        ("Summarize this short note", "small", "low"),
        ("Implement a Python function to sort a list", "medium", "medium"),
        ("Solve this equation", "medium", "medium"),
        ("Design a distributed systems architecture with fault tolerance", "powerful", "high"),
        ("Prove a theorem", "powerful", "high"),
        ("Write a detailed essay", "medium", "medium"),
    ],
)
def test_adaptive_complexity_and_reasoning(prompt: str, tier: str, effort: str) -> None:
    request = chat(prompt, max_tokens=4096, reasoning_effort="auto")
    assert adaptive_complexity(request)[0] == tier
    assert effective_effort(request, "groq", "openai/gpt-oss-120b") == effort
    assert effective_effort(request, "gemini", "gemini-3.8-flash") == effort
    assert effective_effort(request, "openai", "gpt-4o-mini") is None
    explicit = request.model_copy(update={"reasoning_effort": "high"})
    assert effective_effort(explicit, "groq", "openai/gpt-oss-120b") == "high"
    decision = Router(registry()).decide(request, replace(context(), credential_mode="byok"))
    assert decision.desired_tier == tier
    assert "long_output" not in decision.reason_codes


def test_byok_health_preference_and_recovery() -> None:
    router = Router(registry())
    auth = replace(context(), credential_mode="byok", allowed_models=("medium", "powerful"))
    router.health = {
        "medium": {"circuit_state": "OPEN", "time_until_next_state_change": 90},
        "powerful": {"circuit_state": "CLOSED", "latency_ewma_ms": 300},
    }
    decision = router.decide(chat("What is 2+2?"), auth)
    assert decision.desired_tier == "small" and decision.routed_model == "powerful"
    assert decision.health_status == "healthy"
    router.health["medium"]["time_until_next_state_change"] = 0
    probe = router.decide(chat("What is 2+2?"), auth)
    assert probe.routed_model == "medium" and probe.health_status == "recovery_probe"
    router.health["medium"] = {"circuit_state": "HALF_OPEN", "probes": 1}
    assert router.decide(chat("What is 2+2?"), auth).routed_model == "powerful"
    single = replace(auth, allowed_models=("medium",))
    decision = router.decide(chat("Design a distributed systems architecture"), single)
    assert decision.desired_tier == "powerful" and decision.routed_tier == "medium"


def test_byok_quality_deadline_and_capacity_preferences() -> None:
    router = Router(registry())
    auth = replace(context(), credential_mode="byok", allowed_models=("medium", "powerful"))
    router.health = {"medium": {"latency_ewma_ms": 9000}, "powerful": {"latency_ewma_ms": 300}}
    router.deadline_ms = 1000
    decision = router.decide(chat("What is a mutex?"), auth, "quality")
    assert decision.routed_model == "powerful"
    assert (
        "quality_policy_floor" in decision.reason_codes
        and "deadline_preference" in decision.reason_codes
    )
    router.health["medium"] = {"circuit_state": "HALF_OPEN", "probes": 0}
    assert router.decide(chat("hello"), auth).health_status == "recovery_probe"
    router.health["medium"] = {"disabled": True}
    router.health["powerful"] = {"disabled": True}
    assert router.decide(chat("hello"), auth).health_status == "unavailable"
    router.health["medium"] = {"consecutive_failures": 1}
    assert router.decide(chat("hello"), auth).health_status == "unknown"
    assert "X-Gateway-Route-Health" in decision.headers()
    assert adaptive_complexity(chat("calculate 4"))[0] == "small"
    assert adaptive_complexity(chat("word " * 10000))[0] == "medium"
