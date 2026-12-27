# Historical ML routing evaluation runbook

For current adaptive BYOK rules, reasoning and health-aware fallback, see [adaptive routing](phase15-routing.md). This document preserves the earlier ML collection and evaluation procedure.

Real collection, training on real responses and real held-out evaluation are
**PENDING the developer's run**. No paid credits are needed by the tooling.
Limits and model availability depend on your account: set conservative values
from your provider console. Configured prices are **notional** on a free tier.
Do not run several collectors against the same provider account concurrently.

Run commands from the repository root. Keep raw prompts and outputs in
`backend/eval/data/routing/` (gitignored). Do not paste credentials or raw outputs
back for review. All examples use two tiers; use three only if you have three
usable free-tier aliases. Collection uses explicit aliases, never `auto`.

## 1. Configure the gateway

In `backend/models.yaml`, map one enabled alias per usable tier to your provider
and its `api_key_env`. The existing providers are OpenAI, Groq, Gemini and mock;
OpenAI-compatible endpoints can use the existing OpenAI deployment with a
configured `base_url`. Use current model IDs and prices from your account.
Do not copy sample prices into a cost claim without checking them.

```yaml
models:
  - name: free-small
    tier: small
    enabled: true
    context_window: 8192
    input_price_per_1m: 0.1 # replace with your configured notional price
    output_price_per_1m: 0.2
    supports_tools: false
    supports_json_mode: false
    route_priority: 0
    routing: true
    deployments:
      - id: free-small-primary
        provider: openai # replace with an existing supported provider
        upstream_model: YOUR_SMALL_MODEL
        api_key_env: YOUR_PROVIDER_KEY
        base_url: https://YOUR_COMPATIBLE_ENDPOINT/v1
  - name: free-large
    tier: powerful
    enabled: true
    context_window: 32768
    input_price_per_1m: 0.5 # replace
    output_price_per_1m: 1.0
    supports_tools: false
    supports_json_mode: false
    deployments:
      - id: free-large-primary
        provider: openai # replace
        upstream_model: YOUR_LARGER_MODEL
        api_key_env: YOUR_PROVIDER_KEY
        base_url: https://YOUR_COMPATIBLE_ENDPOINT/v1
```

Remove unrelated aliases from this collection configuration, or set `routing:
false` on aliases you do not want auto to choose. Restrict the tenant's
`allowed_models` to your configured aliases. Never select models that incur
charges if your goal is free-tier-only collection. The gateway cannot infer
whether an account is billed. No provider credential is read by the collector;
it uses only a gateway tenant key from the environment.

Bash:

```bash
export YOUR_PROVIDER_KEY='your-free-tier-provider-key'
export ADMIN_TOKEN='your-admin-token'
export GATEWAY_TENANT_KEY='your-gateway-tenant-key'
export TENANT_ID='your-tenant-uuid'
export GATEWAY_URL='http://127.0.0.1:8000'
docker compose up -d --wait postgres redis redis-cache
uv run --directory backend alembic upgrade head
uv run --directory backend uvicorn app.main:app --port 8000
```

PowerShell (run the server in a separate terminal with the same provider env):

```powershell
$env:YOUR_PROVIDER_KEY = 'your-free-tier-provider-key'
$env:ADMIN_TOKEN = 'your-admin-token'
$env:GATEWAY_TENANT_KEY = 'your-gateway-tenant-key'
$env:TENANT_ID = 'your-tenant-uuid'
$env:GATEWAY_URL = 'http://127.0.0.1:8000'
docker compose up -d --wait postgres redis redis-cache
uv run --directory backend alembic upgrade head
uv run --directory backend uvicorn app.main:app --port 8000
```

If using Compose for the API, put credentials in your private `.env`; exporting
an arbitrary key variable alone does not forward it into an existing container.
Create tenants and keys using the existing admin API or `python -m app.cli seed`.
The variables above are placeholders, never repository defaults.

## 2. Build and inspect the corpus

These commands work in bash and PowerShell:

```sh
uv run --directory backend python -m app.eval.build_routing_corpus --out eval/data/routing/corpus.jsonl
```

Default: 640 prompts, eight categories with 80 each, difficulties 1–5. Groups
share phrasing families and stay together in 50/20/30 train/dev/test splits.
Only original synthetic, English, verifiable tasks are generated. The categories
are arithmetic/word problems, classification (sentiment/topic/intent), extraction,
transformation, constrained generation, unique logic orders, trusted snippet
outputs and template multiple choice. The generator executes only its own fixed
Python template; no verifier executes model text. JSON fields, exact/numeric and
choice checks are strong; constraints and regex are weak. This corpus does not
cover open-ended answer quality or establish general production quality.

Import your own local JSONL without downloading anything in the tool:

```sh
uv run --directory backend python -m app.eval.build_routing_corpus --import-jsonl my-prompts.jsonl --out eval/data/routing/corpus.jsonl
```

Each line uses this adapter (unique IDs and meaningful group IDs are required):

```json
{"id":"custom-1","group_id":"custom-family-1","category":"custom","difficulty":2,"messages":[{"role":"user","content":"Return only 4"}],"verifier":{"type":"numeric","expected":4,"tolerance":0},"metadata":{"max_tokens":128}}
```

Verifier alternatives: `{"type":"exact","expected":"text"}`,
`{"type":"choice","expected":"B"}`,
`{"type":"json","fields":{"name":"Ada"},"exact_fields":true}`,
`{"type":"constraints","count":3,"item_type":"string","unique":true,"keywords":["planet"],"max_words":30}`,
or `{"type":"regex","pattern":"[A-Z]{3}"}`. Regex specs are trusted local
input. JSON Schema 2020-12 is available as
`{"type":"schema","schema":{"type":"array","minItems":2,"items":{"type":"string"}}}`;
references are rejected so verification never retrieves remote resources. Specs
must themselves be valid schemas. Structural validity is not semantic correctness.
Regex specs are trusted local
input. Preserve group families when importing correlated examples.

## 3. Dry-run and collect in resumable batches

Commands below work in both shells. Start with a dry-run; it makes no HTTP calls
and does not require keys:

```sh
uv run --directory backend python -m app.eval.collect_routing_data --corpus eval/data/routing/corpus.jsonl --tiers small,powerful --tier-model small=free-small --tier-model powerful=free-large --out eval/data/routing/results.jsonl --daily-state eval/data/routing/daily-ledger.jsonl --max-calls 20 --rpm 2 --tpm 2000 --daily-cap 100 --concurrency 1 --dry-run
```

Run an initial batch after checking aliases and limits:

```sh
uv run --directory backend python -m app.eval.collect_routing_data --corpus eval/data/routing/corpus.jsonl --tiers small,powerful --tier-model small=free-small --tier-model powerful=free-large --out eval/data/routing/results.jsonl --daily-state eval/data/routing/daily-ledger.jsonl --max-calls 20 --rpm 2 --tpm 2000 --daily-cap 100 --concurrency 1
```

Then repeat with `--max-calls 100` each day. Keep the same results and ledger
paths. Daily counters use UTC and count every attempted HTTP call, including
retries, reserved durably before sending. An interrupted response may need a
new call; its original attempt still consumes the daily cap. Successful items
are skipped on resume, including verifier failures. Permanent HTTP failures are
recorded and retried on a later invocation. Retryable 429/5xx/network errors use
backoff and Retry-After, with at most six attempts per item per invocation.
All calls bypass caches and use temperature zero. Keys, headers and HTTP error
bodies are never written; outputs may still contain sensitive prompt-derived data.

Two tiers require 1,280 successful calls; three require 1,920, plus retries.
At 2 RPM, lower-bound request pacing time is 640 or 960 minutes. At a cap of
100 calls/day, expect at least 13 or 20 days. Token limits, provider latency and
retries can extend these estimates. Dry-run reports batch token and pacing-time
estimates; it does not claim actual wall-clock duration.

## 4. Train on TRAIN and calibrate/select on DEV

Scientific dependencies are confined to `--group eval`; neither the runtime nor
the default CI job installs sklearn or numpy. Both shells:

```sh
uv run --directory backend --group eval pytest tests/test_routing_training.py --no-cov
uv run --directory backend --group eval python -m app.eval.train_router --corpus eval/data/routing/corpus.jsonl --results eval/data/routing/results.jsonl --tiers small,powerful --retention 0.98 --out eval/data/routing/artifact.json
```

Only complete prompt/tier grids are used. The target is the smallest passing
tier, or the highest configured tier if none passes. Outputs from a fallback
into a different tier are excluded from labels and
metrics. Prefer dedicated collection aliases without cross-tier fallbacks;
review their recorded resolved model/tier and rerun affected items separately.
Independent binary logistic
classifiers predict tier sufficiency. The shared stable hashed unigrams/bigrams
and engineered features are identical offline and at runtime. Dev logistic
calibration parameters are exported with weights; constant classes use bounded
constant logits. Sparse runtime dot products use the standard library only.

Thresholds come from a dev sweep, minimizing notional cost while retaining at
least 98% of the highest-tier pass rate (`balanced`: at least 99%, `quality`:
100%). These are point estimates, not certified statistical quality guarantees.
Ties choose a higher threshold. No feasible point uses the conservative 1.0
cutoff. When no highest-tier outputs pass, relative quality is undefined and
thresholds remain conservative. The highest **configured** tier is the baseline;
use a powerful alias for a literal powerful-only baseline.

## 5. Evaluate DEV, then freeze and evaluate TEST once

Both shells:

```sh
uv run --directory backend --group eval python -m app.eval.evaluate_routing --corpus eval/data/routing/corpus.jsonl --results eval/data/routing/results.jsonl --artifact eval/data/routing/artifact.json --models models.yaml --leave-one-category-out --out eval/reports/routing/dev.json
uv run --directory backend --group eval python -m app.eval.evaluate_routing --corpus eval/data/routing/corpus.jsonl --results eval/data/routing/results.jsonl --artifact eval/data/routing/artifact.json --models models.yaml --split test --out eval/reports/routing/test.json
```

Review dev first and freeze the artifact. The second command creates an exclusive
test receipt before evaluating and appends test metrics to artifact metadata without changing weights,
calibration or operating points. The receipt records the pre-evaluation artifact
hash; the report also records the corpus hash. This metadata update is not tuning.
Retain that receipt. Never delete it to rerun selection
after seeing test results. The test command does no threshold sweep or LOCO
fitting. LOCO trains without the held category and calibrates on other-category
dev groups, then measures that category's dev groups. Report this separately
from the frozen final test. The protocol is procedural; a local file cannot
prevent someone intentionally deleting the receipt or changing the corpus.

Reports include always-small, highest-tier, oracle, rules under all policies and
ML operating points; dev additionally includes threshold sweeps. Metrics include
sample counts, verifier pass rate, Wilson 95% bounds, paired bootstrap relative
pass bounds (500 resamples), notional cost ratios, under/over routing, tier
distribution and cost-quality frontier. Weak verifiers are counted explicitly.
Inspect incomplete grids and completion errors before interpreting results.

## 6. Install the artifact and enable shadow

Copy the reviewed JSON, bump `policy_version` in
`backend/app/routing/data/rules_v1.json`, and restart gateway workers. The feature
signature covers feature definitions, independently of cache policy version.
Changing feature definitions requires retraining. Startup checks tier sets, hashing dimension,
feature version/signature and model weights. Incompatible or missing artifacts
warn and fall back to rules. The committed bootstrap has no real fitted weights
and only selects the highest configured tier; do not treat it as an ML result.

Bash:

```bash
cp backend/eval/data/routing/artifact.json backend/app/routing/data/ml_artifact.json
curl -fsS -X PATCH "$GATEWAY_URL/admin/tenants/$TENANT_ID/routing" -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' -d '{"mode":"shadow","policy":"balanced","default_tier":"powerful","engine":"ml"}'
```

PowerShell:

```powershell
Copy-Item backend/eval/data/routing/artifact.json backend/app/routing/data/ml_artifact.json
$adminHeaders = @{Authorization="Bearer $env:ADMIN_TOKEN"}
$routingUri = "$env:GATEWAY_URL/admin/tenants/$env:TENANT_ID/routing"
Invoke-RestMethod -Method Patch -Uri $routingUri -Headers $adminHeaders -ContentType 'application/json' -Body '{"mode":"shadow","policy":"balanced","default_tier":"powerful","engine":"ml"}'
```

Shadow serves explicit models unchanged; it stores route metadata and no prompt
or response bodies. `auto` is only offered in live `on` mode. For an initial
rules rollout, use `engine: rules` with the same controls.

## 7. Inspect config, simulate and review statistics

Bash:

```bash
curl -fsS "$GATEWAY_URL/admin/routing/config" -H "Authorization: Bearer $ADMIN_TOKEN"
curl -fsS "$GATEWAY_URL/admin/routing/stats?tenant_id=$TENANT_ID" -H "Authorization: Bearer $ADMIN_TOKEN"
curl -fsS -X POST "$GATEWAY_URL/admin/routing/simulate" -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' -d "{\"tenant_id\":\"$TENANT_ID\",\"messages\":[{\"role\":\"user\",\"content\":\"Classify sentiment: excellent\"}],\"params\":{\"max_tokens\":32},\"policy\":\"cost\"}"
```

PowerShell:

```powershell
Invoke-RestMethod "$env:GATEWAY_URL/admin/routing/config" -Headers $adminHeaders
Invoke-RestMethod "$env:GATEWAY_URL/admin/routing/stats?tenant_id=$env:TENANT_ID" -Headers $adminHeaders
$simulation = @{tenant_id=$env:TENANT_ID;messages=@(@{role='user';content='Classify sentiment: excellent'});params=@{max_tokens=32};policy='cost'} | ConvertTo-Json -Depth 8
Invoke-RestMethod -Method Post "$env:GATEWAY_URL/admin/routing/simulate" -Headers $adminHeaders -ContentType 'application/json' -Body $simulation
```

Simulation makes no provider call and creates no content log. Statistics cover
the last 30 days, use aggregate route fields and token counts, and report shadow
agreement with requested tier, reason counts, latency percentiles and fallback
counts. Notional savings compare live logged tokens/cost with the first enabled
powerful alias by priority/name; deployment overrides and fallbacks affect actual
logged cost. There is no baseline/savings value if powerful is unconfigured.

## 8. Enable live routing and verify

Bash:

```bash
curl -fsS -X PATCH "$GATEWAY_URL/admin/tenants/$TENANT_ID/routing" -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' -d '{"mode":"on"}'
curl -i -X POST "$GATEWAY_URL/v1/chat/completions" -H "Authorization: Bearer $GATEWAY_TENANT_KEY" -H 'Content-Type: application/json' -H 'X-Gateway-Route-Policy: cost' -H 'X-Gateway-Route-Tier: small' -d '{"model":"auto","messages":[{"role":"user","content":"Hello"}],"max_tokens":32}'
```

PowerShell:

```powershell
Invoke-RestMethod -Method Patch $routingUri -Headers $adminHeaders -ContentType 'application/json' -Body '{"mode":"on"}'
$chatHeaders = @{Authorization="Bearer $env:GATEWAY_TENANT_KEY";'X-Gateway-Route-Policy'='cost';'X-Gateway-Route-Tier'='small'}
Invoke-WebRequest -Method Post "$env:GATEWAY_URL/v1/chat/completions" -Headers $chatHeaders -ContentType 'application/json' -Body '{"model":"auto","messages":[{"role":"user","content":"Hello"}],"max_tokens":32}'
```

Inspect the four route headers, nullable request-log fields and admission prices.
Invalid/forbidden/capability-incompatible hints are ignored and flagged. Missing
capabilities after upward tier promotion produce OpenAI-style HTTP 400. A scoring
exception or soft 20 ms elapsed deadline uses the tenant's default tier and a
`fallback_default` reason; CPU work has no network or async waiting. That deadline
detects an overrun after bounded extraction; it cannot preempt a Python function.
Explicit aliases never reroute. Existing Phase 3 execution fallbacks still apply.
`fallback_tiers` in the decision is reserved for Phase 9 and does not execute.

Rollback: patch `mode: off` (hides/disables auto) or `engine: rules`. Tenant
updates evict auth snapshots locally and publish the existing invalidation signal.

Paste back: sanitized model aliases/tiers/prices/capability config, collection
counts and HTTP error counts, artifact metadata (not weights unless needed), dev
and final test JSON/Markdown, LOCO summary, and `/admin/routing/stats` output.
Clearly identify fixture versus real outputs. Do not paste keys or prompt text.

## Part A qualification commands

These commands work in bash and PowerShell:

```sh
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests scripts ../examples
uv run --directory backend --frozen pytest
uv run --directory backend --frozen python scripts/benchmark_routing.py --baseline /tmp/baseline/backend --revision YOUR_COMMIT --output eval/reports/routing/raw/benchmark.json
```

The paired command is for a Linux Topology A qualification container with
`TEST_DATABASE_URL`, `REDIS_URL` and `CACHE_REDIS_URL` pointing to the separate
Compose services, both source revisions on native Linux storage, and no other
test or benchmark workload running. Export baseline `2f0d380` with `git archive`.
The script saves every request, CPU sample and Redis attribution, alternates five
pairs of 200 requests at C20 per case, and uses default gateway timeouts. The
auto comparison uses an explicit same-model Phase 7B baseline because Phase 7B
has no auto alias. Paired intervals use Student t on five pair means (df=4).

## Deferred to later phases

Phase 9: quality checking, escalation/cascading and the general evaluation engine.
Phase 10: observability; Phase 11: dashboard; Phase 12: benchmarking expansion.
No LLM judge, model-generated code execution, tenant-traffic training, embeddings,
online learning, bandits, multimodal routing or Prometheus/Grafana is included.
