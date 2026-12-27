import logging
import time
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict

from app.core.auth import AuthContext
from app.core.errors import GatewayError
from app.registry.models import ModelEntry, ModelRegistry
from app.routing.features import (
    ADAPTIVE_VERSION,
    CONFIG,
    TIERS,
    Policy,
    Tier,
    adaptive_complexity,
    extract,
)
from app.routing.ml import MLArtifact
from app.schemas.chat import ChatRequest
from app.services.auth import model_allowed


class RouteDecision(BaseModel):
    model_config = ConfigDict(frozen=True)
    requested_model: str
    routed_tier: Tier
    desired_tier: Tier | None = None
    health_status: str | None = None
    routed_model: str
    policy: Policy
    engine: Literal["rules", "ml"]
    router_version: str
    confidence: float
    reason_codes: list[str]
    fallback_tiers: list[Tier]
    overridden_by: Literal["none", "header", "tenant"] = "none"
    latency_us: int

    def headers(self) -> dict[str, str]:
        headers = {
            "X-Gateway-Route-Tier": self.routed_tier,
            "X-Gateway-Route-Model": self.routed_model,
            "X-Gateway-Route-Reason": ",".join(self.reason_codes)[:512],
            "X-Gateway-Router-Version": self.router_version,
        }
        if self.desired_tier is not None:
            headers["X-Gateway-Desired-Tier"] = self.desired_tier
        if self.health_status is not None:
            headers["X-Gateway-Route-Health"] = self.health_status
        if any(r.startswith("hint_ignored") for r in self.reason_codes):
            headers["X-Gateway-Route-Hint"] = "ignored"
        return headers


class Router:
    def __init__(self, registry: ModelRegistry, artifact_path: Path | None = None) -> None:
        self.registry = registry
        self.health: dict[str, dict[str, Any]] = {}
        self.deadline_ms: float | None = None
        self.failures = 0
        self.artifact: MLArtifact | None = None
        path = artifact_path or Path(__file__).parent / "data" / "ml_artifact.json"
        try:
            self.artifact = MLArtifact.load(
                path, {m.tier for m in registry.models if m.routing and m.enabled}
            )
        except (OSError, ValueError, KeyError, TypeError):
            logging.getLogger("gateway").warning("routing_ml_unavailable_using_rules")

    def models(self, context: AuthContext) -> list[ModelEntry]:
        return sorted(
            (
                m
                for m in self.registry.models
                if m.enabled and m.routing and model_allowed(context, m.name)
            ),
            key=lambda m: (TIERS.index(m.tier), m.route_priority, m.name),
        )

    def decide(
        self, chat: ChatRequest, context: AuthContext, policy_hint: str = "", tier_hint: str = ""
    ) -> RouteDecision:
        started = time.perf_counter_ns()
        policy: Policy = "balanced"
        if context.routing_policy in CONFIG.thresholds:
            policy = PolicyAdapter(context.routing_policy)
        reasons: list[str] = []
        override: Literal["none", "header", "tenant"] = "none"
        if policy_hint:
            if policy_hint in CONFIG.thresholds:
                policy = PolicyAdapter(policy_hint)
                override = "header"
            else:
                reasons.append("hint_ignored_policy")
        models = self.models(context)
        # Hard filters run before any rule scoring or classifier inference.
        prompt = sum((len(m.text.encode()) + 3) // 4 + 4 for m in chat.messages) + 2
        raw = chat.cache_input
        tools = any(
            raw.get(k) for k in ("tools", "functions", "tool_choice", "function_call")
        ) or any(m.role == "tool" for m in chat.messages)
        structured = bool(chat.response_format and chat.response_format.get("type") != "text")
        eligible = [
            m
            for m in models
            if m.context_window >= prompt + (chat.max_tokens or 0)
            and (not tools or m.supports_tools)
            and (not structured or m.supports_json_mode)
        ]
        if not eligible:
            required = ["context_window"]
            if tools:
                required.append("supports_tools")
            if structured:
                required.append("supports_json_mode")
            raise GatewayError(
                400,
                "No allowed routing model satisfies: " + ", ".join(required),
                "routing_capability_missing",
            )
        engine: Literal["rules", "ml"] = "rules"
        version = CONFIG.router_version
        score = 0.0
        try:
            if context.credential_mode == "byok":
                tier, adaptive_reasons = adaptive_complexity(chat)
                reasons.extend(adaptive_reasons)
                version = ADAPTIVE_VERSION
                score = float(TIERS.index(tier))
            else:
                features = extract(chat)
                score = sum(features.engineered.get(k, 0) * w for k, w in CONFIG.weights.items())
                reasons.extend(k for k in CONFIG.weights if features.engineered.get(k, 0))
                reasons.append("task_" + features.task)
                low, high = CONFIG.thresholds[policy]
                tier = TIERS[0 if score < low else 1 if score < high else 2]
                if context.routing_engine == "ml" and self.artifact is not None:
                    probabilities = self.artifact.predict(features)
                    tier = next(
                        (
                            t
                            for t in TIERS
                            if probabilities.get(t, 0) >= self.artifact.thresholds[policy]
                        ),
                        TIERS[-1],
                    )
                    score = probabilities.get(tier, 0)
                    engine, version = "ml", self.artifact.router_version
                    reasons.append("ml_sufficiency")
                elif context.routing_engine == "ml":
                    reasons.append("ml_fallback_rules")
            if time.perf_counter_ns() - started > 20_000_000:
                raise TimeoutError("routing deadline")
        except Exception:
            self.failures += 1
            tier = TierAdapter(context.routing_default_tier)
            engine, version, score = "rules", CONFIG.router_version, 0
            override = "tenant"
            reasons = ["fallback_default"]
        if tier_hint:
            if tier_hint in TIERS and any(m.tier == tier_hint for m in eligible):
                tier, override = TierAdapter(tier_hint), "header"
                reasons.append("hint_tier")
            else:
                reasons.append("hint_ignored_tier")
        # Map to the configured ceiling before capability promotion. A failed higher
        # tier's capabilities must never cause a downgrade to a smaller model.
        desired_tier = tier
        if (
            context.credential_mode == "byok"
            and policy == "quality"
            and tier == "small"
            and "hint_tier" not in reasons
        ):
            tier = "medium"
            reasons.append("quality_policy_floor")
        ceiling = max(TIERS.index(m.tier) for m in models)
        if TIERS.index(tier) > ceiling:
            tier = TIERS[ceiling]
            reasons.append("available_tier_ceiling")
        selected = next((m for m in eligible if TIERS.index(m.tier) >= TIERS.index(tier)), None)
        if selected is None:
            raise GatewayError(
                400,
                "No allowed model at or above the chosen tier satisfies "
                "context_window, supports_tools and supports_json_mode requirements.",
                "routing_capability_missing",
            )
        elif selected.tier != tier:
            reasons.append("tier_promoted")
        health_status = None
        if context.credential_mode == "byok" and self.health:
            compatible = [m for m in eligible if TIERS.index(m.tier) >= TIERS.index(tier)]
            viable = [(m, self.model_health(m)) for m in compatible]
            available = [(m, h) for m, h in viable if h[0] < 3]
            timely = [
                (m, h)
                for m, h in available
                if self.deadline_ms is None or h[0] != 1 or h[1] < self.deadline_ms
            ]
            if timely and len(timely) < len(available):
                available = timely
                reasons.append("deadline_preference")
            if available:
                original = selected
                selected, health = min(
                    available,
                    key=lambda item: (
                        item[1][0],
                        TIERS.index(item[0].tier),
                        (
                            float(item[0].input_price_per_1m + item[0].output_price_per_1m)
                            if policy == "cost" or item[1][0] == 2
                            else item[1][1]
                        ),
                        item[1][1],
                        item[0].route_priority,
                        item[0].name,
                    ),
                )
                health_status = ("recovery_probe", "healthy", "unknown")[health[0]]
                if selected.name != original.name:
                    reasons.append("health_or_cost_preference")
                if health[0] == 0:
                    reasons.append("bounded_recovery_probe")
            else:
                health_status = "unavailable"
        return RouteDecision(
            requested_model=chat.model,
            routed_tier=selected.tier,
            desired_tier=desired_tier if context.credential_mode == "byok" else None,
            health_status=health_status,
            routed_model=selected.name,
            policy=policy,
            engine=engine,
            router_version=version,
            confidence=score,
            reason_codes=reasons,
            fallback_tiers=[
                t
                for t in TIERS
                if TIERS.index(t) > TIERS.index(selected.tier)
                and any(m.tier == t for m in eligible)
            ],
            overridden_by=override,
            latency_us=(time.perf_counter_ns() - started) // 1000,
        )

    def model_health(self, model: ModelEntry) -> tuple[int, float]:
        ranks = []
        for deployment in model.routes():
            h = self.health.get(deployment.id, {})
            if h.get("disabled") or (
                deployment.max_concurrency is not None
                and h.get("in_flight", 0) >= deployment.max_concurrency
            ):
                ranks.append((3, float("inf")))
            elif h.get("circuit_state") == "OPEN":
                ranks.append(
                    (0, 0.0) if h.get("time_until_next_state_change", 0) <= 0 else (3, float("inf"))
                )
            elif h.get("circuit_state") == "HALF_OPEN":
                ranks.append((0, 0.0) if not h.get("probes") else (3, float("inf")))
            elif h.get("consecutive_failures", 0):
                ranks.append((2, float("inf")))
            else:
                latency = h.get("latency_ewma_ms")
                ranks.append((1, float(latency)) if latency is not None else (2, float("inf")))
        return min(ranks, default=(3, float("inf")))


def PolicyAdapter(value: str) -> Policy:
    return cast(Policy, value)


def TierAdapter(value: str) -> Tier:
    return cast(Tier, value)
