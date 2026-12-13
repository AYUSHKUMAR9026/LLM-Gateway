"""Regenerate the provisioned Grafana dashboards and Prometheus rules."""

# ruff: noqa: E501

import json
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2] / "observability"


def rate(name: str, group: str = "") -> str:
    return f"sum{' by (' + group + ')' if group else ''}(rate(llmgw_{name}_total[5m]))"


def quantile(name: str, percentile: float = 0.95) -> str:
    return f"histogram_quantile({percentile}, sum by (le)(rate(llmgw_{name}_bucket[5m])))"


DASHBOARDS = {
    "Overview": [
        ("Requests / second", rate("http_requests")),
        ("5xx / second", 'sum(rate(llmgw_http_requests_total{status_class="5xx"}[5m]))'),
        ("HTTP p50", quantile("http_duration_seconds", 0.5)),
        ("HTTP p95", quantile("http_duration_seconds")),
        ("HTTP p99", quantile("http_duration_seconds", 0.99)),
        ("Gateway overhead p95", quantile("gateway_overhead_seconds")),
        ("Prompt tokens / second", rate("prompt_tokens")),
        ("Completion tokens / second", rate("completion_tokens")),
        ("Notional cost / second", rate("notional_cost")),
        ("TTFT overhead p95", quantile("ttft_overhead_seconds")),
        ("Active alerts", 'ALERTS{alertstate="firing"}'),
    ],
    "Providers and Deployments": [
        (
            "Provider requests",
            'sum by (provider)(rate(llmgw_requests_total{provider=~"$provider",model=~"$model"}[5m]))',
        ),
        (
            "Provider errors",
            'sum by (provider)(rate(llmgw_requests_total{status="error",provider=~"$provider"}[5m]))',
        ),
        (
            "Upstream p95",
            'histogram_quantile(0.95,sum by (le,provider,deployment)(rate(llmgw_upstream_duration_seconds_bucket{model=~"$model",provider=~"$provider"}[5m])))',
        ),
        ("Circuit (0 closed, 1 probing, 2 open)", 'llmgw_circuit_state{model=~"$model"}'),
        ("In flight", 'llmgw_deployment_inflight{model=~"$model"}'),
        ("Latency EWMA", 'llmgw_deployment_latency_ewma_seconds{model=~"$model"}'),
        ("Retries", rate("retries", "reason")),
        ("Fallbacks", rate("fallback_used", "model")),
        ("Last resort probes", rate("last_resort_probes", "deployment")),
    ],
    "Cache": [
        ("Lookups", rate("cache_lookups", "layer,result")),
        ("Skip reasons", rate("cache_skips", "reason")),
        ("Lookup p95", quantile("cache_lookup_seconds")),
        ("Saved cost / second", rate("saved_cost")),
        ("Saved tokens / second", rate("saved_tokens")),
        ("Semantic entries (sampled)", "llmgw_cache_entries"),
        ("Writer depth", 'llmgw_queue_depth{queue="cache"}'),
        ("Writer drops", 'sum(increase(llmgw_queue_drops_total{queue="cache"}[5m]))'),
        ("Invalidations", rate("cache_invalidations", "scope")),
        ("Freshness", rate("freshness", "result")),
        ("Embedder shed", rate("embedder_shed", "reason")),
        ("Embedder inference p95", quantile("embedder_inference_seconds")),
    ],
    "Routing and Quality": [
        ("Decisions", rate("routing_decisions", "engine,tier,policy")),
        ("Router p95", quantile("router_duration_seconds")),
        ("Shadow agreement", rate("shadow_agreement", "result")),
        ("Cascade outcomes", rate("cascade_outcomes", "result")),
        ("Escalations / second", rate("escalations")),
        ("Evaluator p95", quantile("evaluator_duration_seconds")),
        (
            "Verdicts",
            'sum by (tier,model,result)(rate(llmgw_quality_verdicts_total{model=~"$model"}[5m]))',
        ),
        ("Failed checks", rate("failed_checks", "reason")),
        ("Judge calls", rate("judge_calls", "result")),
        ("Judge cost", rate("judge_cost")),
    ],
    "Reliability Internals": [
        ("Redis latency p95", quantile("redis_duration_seconds")),
        ("Redis errors", rate("redis_errors", "reason")),
        ("Redis fail open", rate("redis_fail_open")),
        ("Redis guard open", "llmgw_redis_guard_open"),
        ("Pool in use", "llmgw_db_pool_in_use"),
        ("Pool waiting", "llmgw_db_pool_waiting"),
        ("Pool acquisition p95", quantile("db_acquire_seconds")),
        ("Queue depth", "llmgw_queue_depth"),
        ("Queue drops", rate("queue_drops", "queue")),
        ("GC pause p99", quantile("gc_pause_seconds", 0.99)),
        ("Event loop lag p99", quantile("event_loop_lag_seconds", 0.99)),
        (
            "Stage p95",
            "histogram_quantile(0.95,sum by (le,stage)(rate(llmgw_stage_duration_seconds_bucket[5m])))",
        ),
        ("Process memory", "process_resident_memory_bytes"),
        ("Metrics failures", rate("metrics_errors")),
    ],
    "Tenants": [
        ("Requests", 'rate(llmgw_tenant_requests_total{tenant=~"$tenant"}[5m])'),
        ("Tokens", 'rate(llmgw_tenant_tokens_total{tenant=~"$tenant"}[5m])'),
        ("Cost", 'rate(llmgw_tenant_cost_total{tenant=~"$tenant"}[5m])'),
        ("Budget ratio", 'llmgw_budget_ratio{tenant=~"$tenant"}'),
        ("Rejections", 'rate(llmgw_tenant_rejections_total{tenant=~"$tenant"}[5m])'),
        ("Limits by scope", rate("rate_limit_rejections", "scope,limit_type")),
        ("Budget events", rate("budget_events", "reason")),
    ],
}


def dashboard(title: str, panels: list[tuple[str, str]]) -> dict[str, Any]:
    return {
        "uid": "llmgw-" + title.lower().replace(" ", "-"),
        "title": "LLM Gateway / " + title,
        "schemaVersion": 40,
        "version": 1,
        "editable": False,
        "tags": ["llmgw"],
        "refresh": "15s",
        "timezone": "browser",
        "time": {"from": "now-1h", "to": "now"},
        "templating": {
            "list": [
                {
                    "name": name,
                    "type": "query",
                    "datasource": {"type": "prometheus", "uid": "prometheus"},
                    "query": f"label_values({metric}, {name})",
                    "includeAll": True,
                    "allValue": ".*",
                    "current": {"text": "All", "value": "$__all"},
                    "refresh": 1,
                }
                for name, metric in (
                    ("model", "llmgw_requests_total"),
                    ("provider", "llmgw_requests_total"),
                    ("tenant", "llmgw_tenant_requests_total"),
                )
            ]
        },
        "panels": [
            {
                "id": index + 1,
                "title": name,
                "type": "timeseries",
                "datasource": {"type": "prometheus", "uid": "prometheus"},
                "gridPos": {"x": index % 2 * 12, "y": index // 2 * 8, "w": 12, "h": 8},
                "targets": [
                    {
                        "refId": "A",
                        "expr": expression,
                        "legendFormat": "{{model}} {{provider}} {{result}} {{stage}} {{queue}} {{tenant}}",
                    }
                ],
                "fieldConfig": {"defaults": {}, "overrides": []},
                "options": {},
            }
            for index, (name, expression) in enumerate(panels)
        ],
    }


def rules() -> dict[str, Any]:
    records: list[dict[str, str]] = []
    for window in ("5m", "30m", "1h", "6h"):
        records.extend(
            [
                {
                    "record": f"llmgw:availability_error_ratio:{window}",
                    "expr": f'sum(rate(llmgw_http_requests_total{{status_class="5xx",endpoint="/v1/chat/completions"}}[{window}])) / clamp_min(sum(rate(llmgw_http_requests_total{{endpoint="/v1/chat/completions"}}[{window}])), 0.001)',
                },
                {
                    "record": f"llmgw:overhead_error_ratio:{window}",
                    "expr": f'(sum(rate(llmgw_gateway_overhead_seconds_count[{window}])) - sum(rate(llmgw_gateway_overhead_seconds_bucket{{le="0.025"}}[{window}]))) / clamp_min(sum(rate(llmgw_gateway_overhead_seconds_count[{window}])), 0.001)',
                },
            ]
        )
    records.append(
        {"record": "llmgw:gateway_overhead:p95", "expr": quantile("gateway_overhead_seconds")}
    )
    definitions = [
        (
            "Elevated5xx",
            "llmgw:availability_error_ratio:5m > 0.01",
            "5m",
            "critical",
            "Inspect request IDs and provider errors; check deployments and Redis fail-closed mode.",
        ),
        (
            "GatewayOverheadHigh",
            "llmgw:gateway_overhead:p95 > 0.025",
            "10m",
            "warning",
            "Inspect stages, queue depths, DB acquisition, loop lag and GC pauses.",
        ),
        (
            "AvailabilityFastBurn",
            "llmgw:availability_error_ratio:1h > 0.0144 and llmgw:availability_error_ratio:5m > 0.0144",
            "2m",
            "critical",
            "99.9% SLO burns at 14.4x. Check providers, circuits and accounting availability.",
        ),
        (
            "AvailabilitySlowBurn",
            "llmgw:availability_error_ratio:6h > 0.006 and llmgw:availability_error_ratio:30m > 0.006",
            "5m",
            "warning",
            "99.9% SLO burns at 6x. Inspect deployment and DB trends.",
        ),
        (
            "LatencyFastBurn",
            "llmgw:overhead_error_ratio:1h > 0.144 and llmgw:overhead_error_ratio:5m > 0.144",
            "2m",
            "critical",
            "99% overhead SLO burns at 14.4x. Inspect stage timing and runtime pauses.",
        ),
        (
            "LatencySlowBurn",
            "llmgw:overhead_error_ratio:6h > 0.06 and llmgw:overhead_error_ratio:30m > 0.06",
            "5m",
            "warning",
            "99% overhead SLO burns at 6x. Inspect DB waits and background work.",
        ),
        (
            "ProviderErrors",
            'sum by(provider)(rate(llmgw_requests_total{status="error"}[5m])) / clamp_min(sum by(provider)(rate(llmgw_requests_total[5m])),0.001) > 0.05',
            "5m",
            "warning",
            "Check provider status, credentials, throttling and retry counters.",
        ),
        (
            "CircuitOpen",
            "llmgw_circuit_state == 2",
            "5m",
            "warning",
            "Inspect deployment failures; confirm credentials and upstream connectivity before resetting.",
        ),
        (
            "AllModelCircuitsOpen",
            "min by(model)(llmgw_circuit_state) == 2",
            "2m",
            "critical",
            "Every configured deployment is open. Restore an upstream or route to a healthy model.",
        ),
        (
            "RedisFailOpen",
            "sum(increase(llmgw_redis_fail_open_total[5m])) > 0",
            "0m",
            "warning",
            "Accounting was skipped. Inspect Redis persistence, latency, transport and reconciliation.",
        ),
        (
            "RedisErrors",
            "sum(rate(llmgw_redis_errors_total[5m])) > 0.1",
            "2m",
            "warning",
            "Inspect reason codes, SLOWLOG without arguments, INFO persistence and native volume placement.",
        ),
        (
            "RedisLatency",
            quantile("redis_duration_seconds") + " > 0.02",
            "5m",
            "warning",
            "Compare the 25 ms command timeout to SLOWLOG, fsync and event loop lag; do not hide stalls with larger defaults.",
        ),
        (
            "WriterDrops",
            'sum by(queue)(increase(llmgw_queue_drops_total{queue=~"usage|cache|monitor|settlement"}[5m])) > 0',
            "0m",
            "critical",
            "Check queue saturation, insert errors and storage. Dropped usage requires accounting investigation.",
        ),
        (
            "EmbedderShed",
            "sum(rate(llmgw_embedder_shed_total[5m])) / clamp_min(sum(rate(llmgw_cache_lookups_total[5m])),0.001) > 0.1",
            "5m",
            "warning",
            "Inspect embedder queue, wait and inference latency; reduce semantic load.",
        ),
        (
            "EventLoopLag",
            quantile("event_loop_lag_seconds", 0.99) + " > 0.1",
            "2m",
            "warning",
            "Inspect synchronous CPU work, GC and host contention.",
        ),
        (
            "GCPause",
            'sum(increase(llmgw_gc_pause_seconds_count[5m])) - sum(increase(llmgw_gc_pause_seconds_bucket{le="0.1"}[5m])) > 0',
            "0m",
            "warning",
            "A pause exceeded 100 ms. Inspect retained objects and allocation pressure; a p95 can hide this.",
        ),
        (
            "DBPoolExhausted",
            "llmgw_db_pool_waiting > 0",
            "2m",
            "critical",
            "Inspect pool acquisition, long transactions, locks and query plans before increasing pool size.",
        ),
        (
            "EscalationSpike",
            "sum(rate(llmgw_escalations_total[5m])) / clamp_min(sum(rate(llmgw_cascade_outcomes_total[5m])),0.001) > 0.5",
            "5m",
            "warning",
            "Compare routing policy, evaluator version, tier verdicts and top-up outcomes.",
        ),
        (
            "QualityPassDrop",
            'sum(rate(llmgw_quality_verdicts_total{result="accept"}[5m])) / clamp_min(sum(rate(llmgw_quality_verdicts_total[5m])),0.001) < 0.8 and sum(rate(llmgw_quality_verdicts_total[5m])) > 0.01',
            "10m",
            "warning",
            "Inspect failed checks and model changes. Heuristic acceptance does not prove correctness.",
        ),
        (
            "RateLimitSpike",
            "sum(rate(llmgw_rate_limit_rejections_total[5m])) > 1",
            "5m",
            "warning",
            "Inspect scope and limit type; investigate traffic changes before raising limits.",
        ),
        (
            "BudgetExceeded",
            'sum(increase(llmgw_budget_events_total{reason="budget_exceeded"}[5m])) > 0',
            "0m",
            "info",
            "Inspect tenant budget and usage ledger; adjust only through the authenticated admin API.",
        ),
    ]
    alerts = [
        {
            "alert": name,
            "expr": expression,
            "for": duration,
            "labels": {"severity": severity},
            "annotations": {"summary": name, "runbook": hint},
        }
        for name, expression, duration, severity, hint in definitions
    ]
    return {
        "groups": [
            {"name": "llmgw-recording", "rules": records},
            {"name": "llmgw-alerts", "rules": alerts},
        ]
    }


def main() -> None:
    for title, panels in DASHBOARDS.items():
        path = ROOT / "grafana" / "dashboards" / (title.lower().replace(" ", "-") + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dashboard(title, panels), indent=2) + "\n")
    generated = rules()
    (ROOT / "prometheus" / "alerts.yml").write_text(yaml.safe_dump(generated, sort_keys=False))
    alerts = {
        rule["alert"]: rule
        for group in generated["groups"]
        for rule in group["rules"]
        if "alert" in rule
    }
    cases = []
    for name, series in (
        ("RedisFailOpen", "llmgw_redis_fail_open_total"),
        ("BudgetExceeded", 'llmgw_budget_events_total{reason="budget_exceeded"}'),
    ):
        rule = alerts[name]
        cases.append(
            {
                "interval": "1m",
                "input_series": [{"series": series, "values": "0+1x10"}],
                "alert_rule_test": [
                    {
                        "eval_time": "5m",
                        "alertname": name,
                        "exp_alerts": [
                            {"exp_labels": rule["labels"], "exp_annotations": rule["annotations"]}
                        ],
                    }
                ],
            }
        )
    samples = {
        'llmgw_http_requests_total{endpoint="/v1/chat/completions",status_class="5xx"}': "0+20x480",
        'llmgw_http_requests_total{endpoint="/v1/chat/completions",status_class="2xx"}': "0+80x480",
        "llmgw_gateway_overhead_seconds_count": "0+100x480",
        'llmgw_gateway_overhead_seconds_bucket{le="0.025"}': "0+50x480",
        'llmgw_gateway_overhead_seconds_bucket{le="0.1"}': "0+100x480",
        'llmgw_gateway_overhead_seconds_bucket{le="+Inf"}': "0+100x480",
        'llmgw_requests_total{provider="mock",status="error"}': "0+20x480",
        'llmgw_requests_total{provider="mock",status="success"}': "0+80x480",
        'llmgw_circuit_state{deployment="dep",model="mock"}': "2+0x480",
        "llmgw_redis_fail_open_total": "0+1x480",
        "llmgw_redis_errors_total": "0+100x480",
        'llmgw_redis_duration_seconds_bucket{le="0.001"}': "0+0x480",
        'llmgw_redis_duration_seconds_bucket{le="0.1"}': "0+100x480",
        'llmgw_redis_duration_seconds_bucket{le="+Inf"}': "0+100x480",
        'llmgw_queue_drops_total{queue="usage"}': "0+1x480",
        "llmgw_embedder_shed_total": "0+100x480",
        "llmgw_cache_lookups_total": "0+200x480",
        'llmgw_event_loop_lag_seconds_bucket{le="0.1"}': "0+0x480",
        'llmgw_event_loop_lag_seconds_bucket{le="0.5"}': "0+100x480",
        'llmgw_event_loop_lag_seconds_bucket{le="+Inf"}': "0+100x480",
        "llmgw_gc_pause_seconds_count": "0+100x480",
        'llmgw_gc_pause_seconds_bucket{le="0.1"}': "0+0x480",
        "llmgw_db_pool_waiting": "1+0x480",
        "llmgw_escalations_total": "0+100x480",
        "llmgw_cascade_outcomes_total": "0+100x480",
        'llmgw_quality_verdicts_total{result="accept"}': "0+100x480",
        'llmgw_quality_verdicts_total{result="reject"}': "0+100x480",
        "llmgw_rate_limit_rejections_total": "0+100x480",
        'llmgw_budget_events_total{reason="budget_exceeded"}': "0+1x480",
    }
    labels = {
        "ProviderErrors": {"provider": "mock"},
        "CircuitOpen": {"deployment": "dep", "model": "mock"},
        "AllModelCircuitsOpen": {"model": "mock"},
        "WriterDrops": {"queue": "usage"},
    }
    for quiet in (False, True):
        cases.append(
            {
                "interval": "1m",
                "input_series": [
                    {"series": name, "values": "0+0x480" if quiet else values}
                    for name, values in samples.items()
                ],
                "alert_rule_test": [
                    {
                        "eval_time": "8h",
                        "alertname": name,
                        "exp_alerts": []
                        if quiet
                        else [
                            {
                                "exp_labels": rule["labels"] | labels.get(name, {}),
                                "exp_annotations": rule["annotations"],
                            }
                        ],
                    }
                    for name, rule in alerts.items()
                ],
            }
        )
    (ROOT / "prometheus/rules.test.yml").write_text(
        yaml.safe_dump(
            {"rule_files": ["alerts.yml"], "evaluation_interval": "1m", "tests": cases},
            sort_keys=False,
        )
    )


if __name__ == "__main__":
    main()
