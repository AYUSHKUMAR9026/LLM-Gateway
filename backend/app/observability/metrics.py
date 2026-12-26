"""Prometheus facade. Bind children at startup; request operations never propagate errors.

No network I/O is performed by this module. Labels come from configuration or bounded
enums, never request bodies. Registry ownership is per application, including tests.
"""

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram
from prometheus_client.core import Metric

BUCKETS = (0.001, 0.003, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)
STAGES = (
    "auth",
    "route",
    "admission",
    "cache_lookup",
    "execute",
    "evaluate",
    "settle",
    "log_enqueue",
)
ALLOWED_LABELS = frozenset(
    {
        "endpoint",
        "method",
        "status_class",
        "provider",
        "model",
        "deployment",
        "tier",
        "layer",
        "result",
        "reason",
        "stage",
        "scope",
        "limit_type",
        "engine",
        "policy",
        "status",
        "stream",
        "cache_status",
        "generation",
        "tenant",
        "queue",
        "version",
        "git_sha",
        "router_version",
        "evaluator_version",
        "lexicon_versions",
        "embedding_model",
        "calibration_version",
    }
)
# All request-derived dimensions have finite domains. Unknown values fold into other.
DOMAINS: dict[str, frozenset[str]] = {
    "reason": frozenset(
        "other timeout connection script guard provider_timeout provider_unavailable "
        "provider_rate_limited provider_auth_error provider_bad_request context_window_exceeded "
        "provider_first_chunk_timeout provider_connection_error provider_quota_exceeded "
        "provider_model_unavailable provider_billing_error provider_circuit_open "
        "request_deadline_exceeded off not_found request_not_executed semantic_shed lookup_timeout "
        "queue_full budget_exceeded warning skipped_redis_error accounting_unavailable "
        "cache_disabled model_cache_disabled tools_present tool_results non_text_content "
        "multiple_choices logprobs audio temperature_missing temperature_too_high "
        "scope_requires_user "
        "input_too_long generation_unavailable request_bypass request_no_cache "
        "uncanonicalizable_request unsupported_language embedder_guard_open embedder_busy "
        "lookup_error response_error response_incomplete response_too_large "
        "producer_cache_disabled "
        "below_accept_threshold verifier_busy verifier_timeout verifier_error "
        "empty truncation degeneration language refusal structured constraints task arithmetic "
        "plausibility".split()
    ),
    "result": frozenset(
        "other success error hit_exact hit_semantic miss skipped bypass stable "
        "semi_dynamic dynamic unknown none disabled accepted escalated escalated_unreserved "
        "escalation_blocked explicit_model multiple_choices skipped_streaming skipped_tools shadow "
        "deadline cap final_tier escalation_skipped_deadline granted blocked_limit expired "
        "skipped_redis_error blocked_redis_error agree disagree accept reject uncertain".split()
    ),
    "tier": frozenset(("small", "medium", "powerful", "other")),
    "engine": frozenset(("rules", "ml", "off", "other")),
    "policy": frozenset(("cost", "balanced", "quality", "other")),
    "scope": frozenset(("global", "tenant", "model", "tag", "key", "all", "other")),
    "limit_type": frozenset(("rpm", "tpm", "other")),
    "layer": frozenset(("exact", "semantic", "combined", "other")),
    "queue": frozenset(("usage", "cache", "settlement", "monitor", "embedder", "other")),
    "generation": frozenset(("0", "1", "2", "other")),
    "model": frozenset(("auto", "other")),
    "provider": frozenset(("cache", "other")),
    "deployment": frozenset(("other",)),
    "tenant": frozenset(("other",)),
}
# name -> (kind, labels). This is also the machine-readable catalog for drift tests.
CATALOG: dict[str, tuple[str, tuple[str, ...]]] = {}


def _catalog(kind: str, labels: str, names: str) -> None:
    for name in names.split():
        CATALOG[name] = (kind, tuple(labels.split()))


_catalog("counter", "", "metrics_errors")
_catalog("counter", "endpoint method status_class", "http_requests")
_catalog("histogram", "endpoint", "http_duration_seconds http_request_bytes http_response_bytes")
_catalog(
    "gauge",
    "",
    "http_inflight redis_guard_open embedder_guard_open_fraction "
    "db_pool_in_use db_pool_waiting cache_entries",
)
_catalog("counter", "model provider status stream cache_status", "requests")
_catalog(
    "counter",
    "model",
    "prompt_tokens completion_tokens notional_cost saved_cost saved_tokens fallback_used all_open",
)
_catalog(
    "histogram", "model", "gateway_overhead_seconds ttft_seconds ttft_overhead_seconds attempts"
)
_catalog("histogram", "provider model deployment", "upstream_duration_seconds")
_catalog(
    "counter",
    "reason",
    "retries redis_errors redis_fail_open redis_fail_closed budget_events cache_skips "
    "embedder_shed embedder_lookup_timeouts judge_failures db_errors failed_checks",
)
_catalog(
    "gauge", "deployment model", "circuit_state deployment_inflight deployment_latency_ewma_seconds"
)
_catalog("counter", "deployment", "circuit_transitions last_resort_probes")
_catalog("counter", "scope limit_type", "rate_limit_rejections")
_catalog("gauge", "tenant", "budget_ratio")
_catalog("counter", "tenant", "tenant_requests tenant_tokens tenant_cost tenant_rejections")
_catalog("histogram", "stage", "redis_duration_seconds stage_duration_seconds")
_catalog("counter", "result", "top_up shadow_agreement cascade_outcomes judge_calls")
_catalog("counter", "layer result", "cache_lookups")
_catalog("histogram", "layer", "cache_lookup_seconds")
_catalog("counter", "scope", "cache_invalidations generation_refreshes")
_catalog("counter", "result", "freshness")
_catalog("gauge", "queue", "queue_depth")
_catalog("counter", "queue", "queue_drops batch_insert_failures")
_catalog("histogram", "queue", "batch_insert_seconds")
_catalog(
    "histogram",
    "",
    "embedder_wait_seconds embedder_inference_seconds router_duration_seconds "
    "evaluator_duration_seconds db_acquire_seconds event_loop_lag_seconds",
)
_catalog("counter", "engine tier policy", "routing_decisions")
_catalog("counter", "tier model result", "quality_verdicts")
_catalog("counter", "", "escalations judge_cost")
_catalog("histogram", "generation", "gc_pause_seconds")
_catalog(
    "gauge",
    "version git_sha router_version evaluator_version lexicon_versions "
    "embedding_model calibration_version",
    "build_info",
)


class Child:
    __slots__ = ("raw", "errors", "active")

    def __init__(self, raw: Any = None, errors: Any = None) -> None:
        self.raw, self.errors = raw, errors
        self.active = False

    def _error(self) -> None:
        try:
            self.errors.inc()
        except Exception:
            pass

    def inc(self, value: float = 1) -> None:
        try:
            self.raw.inc(value)
            self.active = True
        except Exception:
            self._error()

    def dec(self) -> None:
        try:
            self.raw.dec()
            self.active = True
        except Exception:
            self._error()

    def set(self, value: float) -> None:
        try:
            self.raw.set(value)
            self.active = True
        except Exception:
            self._error()

    def observe(self, value: float) -> None:
        try:
            self.raw.observe(value)
            self.active = True
        except Exception:
            self._error()


class NullChild(Child):
    def inc(self, value: float = 1) -> None:
        pass

    def dec(self) -> None:
        pass

    def set(self, value: float) -> None:
        pass

    def observe(self, value: float) -> None:
        pass


NULL = NullChild()


class ActiveCollector:
    """Expose used children through the public collector API, avoiding zero bucket expansion.

    Binding still allocates children at startup. Unused labeled series retain their
    HELP/TYPE family but do not expand into thousands of zero-valued samples.
    """

    def __init__(self, metrics: "Metrics") -> None:
        self.metrics = metrics

    def collect(self) -> Iterable[Metric]:
        groups: dict[str, list[tuple[tuple[str, ...], Child]]] = defaultdict(list)
        for (name, labels), child in self.metrics.children.copy().items():
            if child.active:
                groups[name].append((labels, child))
        for name, raw in self.metrics.families.items():
            kind, labels = CATALOG[name]
            if not labels:
                yield from raw.collect()
                continue
            output = Metric("llmgw_" + name, name.replace("_", " "), kind)
            for values, child in groups[name]:
                fixed = dict(zip(labels, values, strict=True))
                for family in child.raw.collect():
                    for sample in family.samples:
                        output.add_sample(
                            sample.name,
                            fixed | sample.labels,
                            sample.value,
                            sample.timestamp,
                            sample.exemplar,
                        )
            yield output


class Metrics:
    def __init__(self, enabled: bool = True, *, series_budget: int = 50000) -> None:
        self.enabled = enabled
        self.domains = DOMAINS.copy()
        self.registry = CollectorRegistry()
        self.exposition_registry = CollectorRegistry()
        self.families: dict[str, Any] = {}
        self.children: dict[tuple[str, tuple[str, ...]], Child] = {}
        self.series_budget, self.series = series_budget, 0
        self.errors: Any = None
        if enabled:
            for name, (kind, labels) in CATALOG.items():
                cls = {"counter": Counter, "gauge": Gauge, "histogram": Histogram}[kind]
                options: dict[str, Any] = {"registry": self.registry}
                if kind == "histogram":
                    options["buckets"] = (
                        (64, 256, 1024, 4096, 16384, 65536, 262144, 1048576)
                        if name.endswith("bytes")
                        else (0, 1, 2, 3, 5, 10, 20)
                        if name == "attempts"
                        else BUCKETS
                    )
                if kind == "gauge":
                    options["multiprocess_mode"] = "livesum"
                self.families[name] = cls(
                    "llmgw_" + name, name.replace("_", " "), labels, **options
                )
            self.errors = self.families["metrics_errors"]
        self.stage_children = tuple(self.bind("stage_duration_seconds", stage) for stage in STAGES)
        self.exposition_registry.register(ActiveCollector(self))

    def bind(self, name: str, *labels: str) -> Child:
        if not self.enabled:
            return NULL
        try:
            key = (name, labels)
            if key in self.children:
                return self.children[key]
            kind, names = CATALOG[name]
            normalized = tuple(
                value if label not in self.domains or value in self.domains[label] else "other"
                for label, value in zip(names, labels, strict=True)
            )
            labels = normalized
            key = (name, labels)
            if key in self.children:
                return self.children[key]
            cost = len(BUCKETS) + 4 if kind == "histogram" else 2
            if self.series + cost > self.series_budget:
                raise ValueError("Metrics series budget exceeded")
            family = self.families[name]
            child = Child(family.labels(*labels) if names else family, self.errors)
            self.children[key] = child
            self.series += cost
            return child
        except Exception:
            Child(errors=self.errors)._error()
            return NULL

    def prebind(self, name: str, values: Iterable[tuple[str, ...]]) -> None:
        for labels in values:
            self.bind(name, *labels)
