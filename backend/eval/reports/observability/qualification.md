# Phase 10 qualification

The Step 0 rerun is valid: 20/200 escalations, 20 top-ups, zero measured Redis
errors. Raw data: [step0-escalation-final.json](step0-escalation-final.json).
Historical Phase 9 errors cannot be retrospectively classified. A server stall
was observed; fsync causality is not established. See the
[carry-over evidence](../../../../docs/observability.md).

Local checks so far: full Linux suite 2,112 passed / 7 skipped; expanded focused
observability suite 34 passed; Ruff/format/strict mypy pass; all 30 Prometheus rules
validate and every alert passes positive and idle fixtures. The Compose profile
passes target health, Grafana datasource/dashboard and PromQL smoke checks.

Paired performance qualification is being rerun after reducing collector heap.
Earlier raw runs remain committed for review; their intervals are not a claim
that the final build meets the overhead target. This report will be updated with
the final tables and hosted CI receipt when those checks finish.
