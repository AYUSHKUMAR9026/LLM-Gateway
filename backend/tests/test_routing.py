from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from app.core.auth import AuthContext
from app.core.errors import GatewayError
from app.registry.models import ModelEntry, ModelRegistry
from app.routing.features import CONFIG, TIERS, extract, load_config, sparse_features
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
def test_rules_table(policy: str, task: str, variant: int) -> None:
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
