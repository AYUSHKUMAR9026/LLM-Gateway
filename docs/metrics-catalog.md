# Metrics catalog

Counter exposition names append `_total`; histogram samples append `_bucket`,
`_count` and `_sum`. All names below include the gateway prefix.
See [cardinality and exposure](observability.md) for domains and operational limits.

| Family | Type | Labels |
| --- | --- | --- |
| `llmgw_metrics_errors` | counter |  |
| `llmgw_http_requests` | counter | endpoint, method, status_class |
| `llmgw_http_duration_seconds` | histogram | endpoint |
| `llmgw_http_request_bytes` | histogram | endpoint |
| `llmgw_http_response_bytes` | histogram | endpoint |
| `llmgw_http_inflight` | gauge |  |
| `llmgw_redis_guard_open` | gauge |  |
| `llmgw_embedder_guard_open_fraction` | gauge |  |
| `llmgw_db_pool_in_use` | gauge |  |
| `llmgw_db_pool_waiting` | gauge |  |
| `llmgw_cache_entries` | gauge |  |
| `llmgw_requests` | counter | model, provider, status, stream, cache_status |
| `llmgw_prompt_tokens` | counter | model |
| `llmgw_completion_tokens` | counter | model |
| `llmgw_notional_cost` | counter | model |
| `llmgw_saved_cost` | counter | model |
| `llmgw_saved_tokens` | counter | model |
| `llmgw_fallback_used` | counter | model |
| `llmgw_all_open` | counter | model |
| `llmgw_gateway_overhead_seconds` | histogram | model |
| `llmgw_ttft_seconds` | histogram | model |
| `llmgw_ttft_overhead_seconds` | histogram | model |
| `llmgw_attempts` | histogram | model |
| `llmgw_upstream_duration_seconds` | histogram | provider, model, deployment |
| `llmgw_retries` | counter | reason |
| `llmgw_redis_errors` | counter | reason |
| `llmgw_redis_fail_open` | counter | reason |
| `llmgw_redis_fail_closed` | counter | reason |
| `llmgw_budget_events` | counter | reason |
| `llmgw_cache_skips` | counter | reason |
| `llmgw_embedder_shed` | counter | reason |
| `llmgw_embedder_lookup_timeouts` | counter | reason |
| `llmgw_judge_failures` | counter | reason |
| `llmgw_db_errors` | counter | reason |
| `llmgw_failed_checks` | counter | reason |
| `llmgw_circuit_state` | gauge | deployment, model |
| `llmgw_deployment_inflight` | gauge | deployment, model |
| `llmgw_deployment_latency_ewma_seconds` | gauge | deployment, model |
| `llmgw_circuit_transitions` | counter | deployment |
| `llmgw_last_resort_probes` | counter | deployment |
| `llmgw_rate_limit_rejections` | counter | scope, limit_type |
| `llmgw_budget_ratio` | gauge | tenant |
| `llmgw_tenant_requests` | counter | tenant |
| `llmgw_tenant_tokens` | counter | tenant |
| `llmgw_tenant_cost` | counter | tenant |
| `llmgw_tenant_rejections` | counter | tenant |
| `llmgw_redis_duration_seconds` | histogram | stage |
| `llmgw_stage_duration_seconds` | histogram | stage |
| `llmgw_top_up` | counter | result |
| `llmgw_shadow_agreement` | counter | result |
| `llmgw_cascade_outcomes` | counter | result |
| `llmgw_judge_calls` | counter | result |
| `llmgw_cache_lookups` | counter | layer, result |
| `llmgw_cache_lookup_seconds` | histogram | layer |
| `llmgw_cache_invalidations` | counter | scope |
| `llmgw_generation_refreshes` | counter | scope |
| `llmgw_freshness` | counter | result |
| `llmgw_queue_depth` | gauge | queue |
| `llmgw_queue_drops` | counter | queue |
| `llmgw_batch_insert_failures` | counter | queue |
| `llmgw_batch_insert_seconds` | histogram | queue |
| `llmgw_embedder_wait_seconds` | histogram |  |
| `llmgw_embedder_inference_seconds` | histogram |  |
| `llmgw_router_duration_seconds` | histogram |  |
| `llmgw_evaluator_duration_seconds` | histogram |  |
| `llmgw_db_acquire_seconds` | histogram |  |
| `llmgw_event_loop_lag_seconds` | histogram |  |
| `llmgw_routing_decisions` | counter | engine, tier, policy |
| `llmgw_quality_verdicts` | counter | tier, model, result |
| `llmgw_escalations` | counter |  |
| `llmgw_judge_cost` | counter |  |
| `llmgw_gc_pause_seconds` | histogram | generation |
| `llmgw_build_info` | gauge | version, git_sha, router_version, evaluator_version, lexicon_versions, embedding_model, calibration_version |
