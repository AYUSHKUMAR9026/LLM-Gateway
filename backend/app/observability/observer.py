"""Read completed request metadata and existing bounded runtime counters.

The gateway owns business state; instrumentation only reads it. No content is copied.
"""

import asyncio
import time
from datetime import UTC, datetime, timedelta
from itertools import product
from typing import Any

from sqlalchemy import func, select

from app.db.models import CacheEntry, RequestLog, Tenant
from app.observability.metrics import CATALOG, DOMAINS, STAGES, Metrics

FIXED_VALUES: dict[str, tuple[str, ...]] = {
    "quality_verdicts": ("accept", "reject", "uncertain", "other"),
    "cache_lookups": ("hit_exact", "hit_semantic", "miss", "skipped", "other"),
    "top_up": ("granted", "blocked_limit", "expired", "skipped_redis_error", "blocked_redis_error"),
    "freshness": ("stable", "semi_dynamic", "dynamic", "unknown", "other"),
    "cascade_outcomes": (
        "none",
        "disabled",
        "accepted",
        "escalated",
        "escalated_unreserved",
        "escalation_blocked",
        "explicit_model",
        "multiple_choices",
        "skipped_streaming",
        "skipped_tools",
        "shadow",
        "escalation_skipped_deadline",
        "other",
    ),
    "shadow_agreement": ("agree", "disagree"),
    "judge_calls": ("success", "error"),
    "judge_failures": ("other",),
    "embedder_shed": ("other",),
    "embedder_lookup_timeouts": ("other",),
    "db_errors": ("other",),
    "budget_events": ("budget_exceeded", "warning"),
    "redis_errors": ("timeout", "connection", "script", "other"),
    "redis_fail_open": ("other",),
    "redis_fail_closed": ("other",),
    "retries": (
        "provider_timeout",
        "provider_unavailable",
        "provider_rate_limited",
        "provider_auth_error",
        "provider_bad_request",
        "context_window_exceeded",
        "request_deadline_exceeded",
        "other",
    ),
    "failed_checks": (
        "empty",
        "truncation",
        "degeneration",
        "language",
        "refusal",
        "structured",
        "constraints",
        "task",
        "arithmetic",
        "plausibility",
        "other",
    ),
}


def reason(value: str | None) -> str:
    return value if value in DOMAINS["reason"] else "other"


class Observer:
    def __init__(
        self, metrics: Metrics, aliases: list[str], deployments: list[tuple[str, str, str]]
    ) -> None:
        self.metrics = metrics
        self.aliases = frozenset((*aliases, "auto", "other"))
        self.deployments = deployments
        self.deployment_labels = {d[2]: d for d in deployments}
        self.providers = frozenset((*[d[0] for d in deployments], "cache", "other"))
        metrics.domains.update(
            model=self.aliases,
            provider=self.providers,
            deployment=frozenset((*self.deployment_labels, "other")),
        )
        self.tenants: frozenset[str] = frozenset()
        self.tenant_labels = False
        self.previous: dict[tuple[str, str], float] = {}
        if metrics.enabled:
            for name, (_kind, labels) in CATALOG.items():
                if not labels:
                    metrics.bind(name)
                elif all(label in metrics.domains for label in labels) and "tenant" not in labels:
                    domains = [metrics.domains[label] for label in labels]
                    if name in FIXED_VALUES:
                        domains[-1] = frozenset(FIXED_VALUES[name])
                    metrics.prebind(name, product(*domains))
            for name in (
                "prompt_tokens",
                "completion_tokens",
                "notional_cost",
                "saved_cost",
                "saved_tokens",
                "fallback_used",
                "all_open",
                "gateway_overhead_seconds",
                "ttft_seconds",
                "ttft_overhead_seconds",
                "attempts",
            ):
                metrics.prebind(name, ((alias,) for alias in self.aliases))
            metrics.prebind(
                "requests",
                product(
                    self.aliases,
                    self.providers,
                    ("success", "error"),
                    ("true", "false"),
                    ("hit_exact", "hit_semantic", "miss", "skipped", "other"),
                ),
            )
            metrics.prebind("upstream_duration_seconds", deployments)
            metrics.prebind("stage_duration_seconds", ((s,) for s in STAGES))
            # An unused deployment starts closed; absence must not look like all-open.
            for _provider, model, deployment in deployments:
                metrics.bind("circuit_state", deployment, model).set(0)

    def configure_tenants(self, slugs: list[str], maximum: int) -> None:
        self.tenant_labels = True
        self.tenants = frozenset(slugs[:maximum])
        self.metrics.domains["tenant"] = self.tenants | {"other"}
        for name in (
            "tenant_requests",
            "tenant_tokens",
            "tenant_cost",
            "tenant_rejections",
            "budget_ratio",
        ):
            self.metrics.prebind(name, ((s,) for s in (*self.tenants, "other")))

    async def select_tenants(self, database: Any, maximum: int) -> None:
        try:
            async with asyncio.timeout(1), database.sessions() as session:
                rows = await session.scalars(
                    select(Tenant.slug)
                    .outerjoin(
                        RequestLog,
                        (RequestLog.tenant_id == Tenant.id)
                        & (RequestLog.created_at >= datetime.now(UTC) - timedelta(days=30)),
                    )
                    .group_by(Tenant.id)
                    .order_by(func.count(RequestLog.id).desc(), Tenant.slug)
                    .limit(maximum)
                )
                self.configure_tenants(list(rows), maximum)
        except Exception:
            self.metrics.bind("metrics_errors").inc()

    async def sample_entries(self, state: Any) -> None:
        try:
            async with asyncio.timeout(0.5), state.database.sessions() as session:
                count = await session.scalar(select(func.count()).select_from(CacheEntry))
                self.metrics.bind("cache_entries").set(count or 0)
        except Exception:
            self.metrics.bind("metrics_errors").inc()

    def request(self, accounting: Any) -> None:
        if not self.metrics.enabled or accounting is None:
            return
        try:
            self._request(accounting)
        except Exception:
            self.metrics.bind("metrics_errors").inc()

    def _request(self, a: Any) -> None:
        m = self.metrics
        alias = a.request.model if a.request.model in self.aliases else "other"
        target = a.model
        provider = target.provider if target and target.provider in self.providers else "other"
        cache = a.cache.status if a.cache else "skipped"
        cache = cache if cache in ("hit_exact", "hit_semantic", "miss", "skipped") else "other"
        error = a.error is not None
        m.bind(
            "requests",
            alias,
            provider,
            "error" if error else "success",
            "true" if a.request.stream else "false",
            cache,
        ).inc()
        upstream = 0.0
        reports = a.execution.attempts if a.execution else ()
        previous_error = None
        for attempt in reports:
            duration = attempt.latency_ms / 1000
            upstream += duration
            deployment_labels = self.deployment_labels.get(attempt.deployment_id or "")
            if deployment_labels:
                m.bind(
                    "upstream_duration_seconds",
                    *deployment_labels,
                ).observe(duration)
            if attempt.attempt_number > 1 and previous_error:
                m.bind("retries", reason(previous_error)).inc()
            previous_error = attempt.error_type
        m.bind("gateway_overhead_seconds", alias).observe(
            max(0, time.perf_counter() - a.started - upstream)
        )
        m.bind("attempts", alias).observe(len(reports))
        if a.execution and a.execution.fallback_used:
            m.bind("fallback_used", alias).inc()
        if a.ttft is not None:
            m.bind("ttft_seconds", alias).observe(float(a.ttft) / 1000)
            if a.execution and a.execution.upstream_ttft_seconds is not None:
                m.bind("ttft_overhead_seconds", alias).observe(
                    max(0, float(a.ttft) / 1000 - a.execution.upstream_ttft_seconds)
                )
        if self.tenant_labels:
            tenant = a.context.tenant_slug if a.context.tenant_slug in self.tenants else "other"
            m.bind("tenant_requests", tenant).inc()
            if error:
                m.bind("tenant_rejections", tenant).inc()
        if error and a.execution and getattr(a.execution, "all_deployments_open", False):
            m.bind("all_open", alias).inc()
        if a.usage:
            prompt, completion = a.usage.prompt_tokens, a.usage.completion_tokens
            if a.cascade_steps:
                prompt = sum(s["prompt_tokens"] for s in a.cascade_steps)
                completion = sum(s["completion_tokens"] for s in a.cascade_steps)
            m.bind("prompt_tokens", alias).inc(prompt)
            m.bind("completion_tokens", alias).inc(completion)
            cost = (
                float(target.input_price_per_1m * prompt + target.output_price_per_1m * completion)
                / 1000000
                if target
                else 0
            )
            if a.cascade_steps:
                cost = sum(float(s["cost"]) for s in a.cascade_steps)
            m.bind("notional_cost", alias).inc(cost)
            if self.tenant_labels:
                tenant = a.context.tenant_slug if a.context.tenant_slug in self.tenants else "other"
                m.bind("tenant_tokens", tenant).inc(prompt + completion)
                m.bind("tenant_cost", tenant).inc(cost)
        if a.cache:
            if cache == "skipped":
                m.bind("cache_lookups", "exact", "skipped").inc()
            if a.cache.reason:
                m.bind("cache_skips", reason(a.cache.reason)).inc()
            m.bind("freshness", a.cache.freshness_class).inc()
            if a.cache.entry:
                m.bind("saved_cost", alias).inc(float(a.cache.entry.original_cost))
                m.bind("saved_tokens", alias).inc(a.cache.entry.response.usage.total_tokens)
        outcome = a.cascade_outcome if a.cascade_outcome in DOMAINS["result"] else "other"
        m.bind("cascade_outcomes", outcome).inc()
        if outcome in ("escalated", "escalated_unreserved"):
            m.bind("escalations").inc()
        if a.route:
            route = a.route
            m.bind("routing_decisions", route.engine, route.routed_tier, route.policy).inc()
            m.bind("router_duration_seconds").observe(route.latency_us / 1000000)
            if a.context.routing_mode == "shadow":
                m.bind(
                    "shadow_agreement",
                    "agree" if target and target.tier == route.routed_tier else "disagree",
                ).inc()
        if a.quality:
            m.bind(
                "quality_verdicts",
                target.tier or "other" if target else "other",
                alias,
                a.quality.verdict,
            ).inc()
            m.bind("evaluator_duration_seconds").observe(a.quality.latency_us / 1000000)
            for check in a.quality.checks:
                if check.status == "fail":
                    m.bind("failed_checks", check.name).inc()

    def delta(self, name: str, key: str, value: float, *labels: str) -> None:
        previous = self.previous.get((name, key), 0)
        self.metrics.bind(name, *labels).inc(max(0, value - previous))
        self.previous[name, key] = value

    def sample(self, state: Any) -> None:
        try:
            self._sample(state)
        except Exception:
            self.metrics.bind("metrics_errors").inc()

    def _sample(self, s: Any) -> None:
        m = self.metrics
        for name, obj, dropped in (
            ("usage", s.usage_logger, s.usage_logger.dropped_records),
            ("cache", s.cache, s.cache.counters["queue_drops"]),
            ("monitor", s.usage_logger.quality, s.usage_logger.quality.dropped),
        ):
            m.bind("queue_depth", name).set(obj.queue.qsize())
            self.delta("queue_drops", name, dropped, name)
        m.bind("queue_depth", "settlement").set(len(s.limits.pending))
        self.delta(
            "queue_drops", "settlement", s.limits.counters["reconcile_queue_overflow"], "settlement"
        )
        for runtime_name, runtime in (("foreground", s.redis), ("background", s.limits.background)):
            if runtime is None:
                continue
            for code in ("timeout", "connection", "script", "other"):
                self.delta(
                    "redis_errors", runtime_name + code, runtime.counters["errors:" + code], code
                )
            for mode in ("fail_open", "fail_closed"):
                self.delta("redis_" + mode, runtime_name, runtime.counters[mode], "other")
        m.bind("redis_guard_open").set(float(time.monotonic() < s.redis.blocked_until))
        for code in (
            "ok",
            "rate_limited",
            "blocked",
            "expired",
            "skipped_redis_error",
            "blocked_redis_error",
        ):
            label = {
                "ok": "granted",
                "rate_limited": "blocked_limit",
                "blocked": "blocked_limit",
            }.get(code, code)
            self.delta("top_up", code, s.limits.counters["top_up:" + code], label)
        pool = s.database.engine.pool
        m.bind("db_pool_in_use").set(pool.checkedout())
        scheduler = getattr(s.cache.raw_embedder, "scheduler", None)
        if scheduler is not None:
            m.bind("queue_depth", "embedder").set(scheduler.queued)
        m.bind("embedder_guard_open_fraction").set(s.cache.semantic_guard.open_fraction())
        for _provider, model, deployment in self.deployments:
            health = s.gateway.health.states.get(deployment)
            if health is None:
                continue
            m.bind("circuit_state", deployment, model).set(
                {"CLOSED": 0, "HALF_OPEN": 1, "OPEN": 2}[health.state]
            )
            m.bind("deployment_inflight", deployment, model).set(health.inflight)
            m.bind("deployment_latency_ewma_seconds", deployment, model).set(
                (health.latency_ewma or 0) / 1000
            )
            transitions = sum(v for k, v in health.counters.items() if "->" in k)
            self.delta("circuit_transitions", deployment, transitions, deployment)
            self.delta("last_resort_probes", deployment, health.counters["last_resort"], deployment)
        for key, name in (
            ("semantic_shed", "embedder_shed"),
            ("lookup_timeouts", "embedder_lookup_timeouts"),
        ):
            self.delta(name, key, s.cache.counters[key], "other")

    async def run(self, state: Any) -> None:
        tick = 0
        while True:
            self.sample(state)
            if tick % 60 == 0:
                await self.sample_entries(state)
            tick += 1
            await asyncio.sleep(1)
