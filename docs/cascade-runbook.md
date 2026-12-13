# Phase 9 cascade runbook

Quality evaluation is not a correctness guarantee. Deterministic checks detect
some formatting, syntax and arithmetic failures. They miss well-formed wrong
answers, including factual errors. English-oriented prompt patterns skip uncertain
interpretations. No real-provider measurements are claimed here.

See the [qualification report](../backend/eval/reports/cascade/qualification.md)
for measured results, raw artifacts, acceptance evidence and pending real runs.

The runtime evaluator accepts only message text, generation parameters and answer
text/metadata. It cannot receive corpus verifier specifications or expected answers.
Offline tools must run the evaluator before joining predictions to verifier labels.
Python blocks are parsed with `ast.parse`; generated code is never executed.
Arithmetic uses bounded whitelisted AST traversal, without names, calls or powers.

| Check | Severity | Scope |
| --- | --- | --- |
| Empty | Hard | Whitespace-only output |
| Truncation | Hard | `length`, except explicit client caps of at most 128 tokens |
| Degeneration | Soft/hard | Repeated trigrams, tokens and lines; versioned thresholds |
| Language | Soft | Dominant script, small stopword lexicons and explicit requested-language cues; uncertain cases skipped |
| Refusal | Soft | Recorded; neutral by default |
| Structured | Hard | JSON parse, fence stripping and bounded safe schema validation |
| Constraints | Hard | High-confidence counts, labels, required/forbidden quoted keywords |
| Task | Hard | Option/label, code block, Python syntax, JSON block, numeric presence |
| Arithmetic | Hard | Strict expression/simple sum/product/difference and unambiguous numeric answer |
| Plausibility | Soft | Extreme length mismatch for explicit detail/brevity requests |

Hard failures reject; soft failures yield uncertain; passing and skipped checks
accept. Skips are neutral. Refusal escalates only when explicitly configured.
The default scan bound is 20,000 characters for both prompt and response. JSON
beyond this bound is skipped rather than incorrectly rejecting a partial document.
Schemas containing references, patterns or combinatorial keywords are skipped:
runtime evaluation never resolves network references or runs unbounded regexes.
Evaluator exceptions accept and increment a failure counter.

The strict quality profile cache namespace is intentionally conservative: one
profile never serves another. Effective routing policy and raw tier hint also
separate `auto` exact keys and semantic fingerprints. The `v3` exact namespace
invalidates prior exact entries. Generation invalidation remains available.
The profile includes the cascade acceptance version as well as evaluator version,
so changing the acceptance/cache contract cannot reuse an earlier draft profile.

Validation from the repository root works in bash and PowerShell:

```sh
docker compose up --detach --wait postgres redis redis-cache
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests scripts ../examples
uv run --directory backend --frozen pytest
```

Start the application with `docker compose up --build --detach --wait`, then
`docker compose exec -T api alembic upgrade head`. The existing
[clean-clone setup](../README.md#start-from-a-clean-clone) includes separate bash
and PowerShell seed/key commands. For local `uv` migration commands below, use
the configured development database environment. Set BASE, TENANT_ID and
ADMIN_TOKEN for the intended tenant; enable its existing routing configuration
before using `auto`. Cascading does not grant access to additional model aliases.

Real collection, real judge evaluation and real-model quality results: **PENDING**.
Never start a large real-model job as part of local qualification. Judge execution
will send both prompt and candidate answer to the configured provider when enabled.

```mermaid
flowchart TD
  R[Route auto] --> A[Reserve routed step]
  A --> C[Strict profile cache lookup]
  C -->|hit| H[Return cached accepted answer; no evaluation]
  C -->|miss| E[Execute with retries and failure fallback]
  E --> Q[Bounded deterministic checks]
  Q -->|accept or default uncertain| S[Serve answer]
  Q -->|reject or configured uncertain| T{Higher allowed tier, deadline, escalation cap?}
  T -->|no| S
  T -->|yes| B{Atomic incremental reservation}
  B -->|refused| S
  B -->|reserved| E
  S --> L[Settle total attempts; client usage describes served answer]
```

Streaming, tools/function calls, multiple choices, explicit models and cascade-off
requests skip cascading. Streaming is never buffered to decide an escalation.
Text is assembled up to the evaluator bound for post-completion monitoring.
Non-cascaded responses enter a separate bounded queue (256 jobs); a full queue
drops quality work, counts the drop and preserves the usage log. Cache hits skip
evaluation. Monitoring delays log persistence, not response delivery; log flush
drains monitoring first to avoid races. Shutdown drains for two seconds before
dropping pending quality work and preserving its usage records.

`request_logs.cost` includes all completed cascade steps and judge calls, including
discarded answers. `cost_final_step` is the served generation's cost;
`cost_cascade_overhead` is discarded generations' cost. Judge cost is separately
available in `judge_calls`. Thus total cost equals final + cascade overhead + judge
cost. Client-visible `usage` describes the final answer only. Request log tokens
describe all cascade generations; judge tokens are in `judge_calls`. Judge calls
have their own reservations, settle separately and bypass every response cache.

The optional judge uses the existing executor, tenant limits and budgets plus an
atomic tenant Redis sliding 60-second call limit. Judge charges use the parent
request's billing period. Recovery recognizes judge settlement IDs so rebuilding
Redis from durable totals cannot double-charge a logged judge call. Its strict JSON parser accepts only verdict, integer
score 1–5 and a bounded reason. Candidate and prompt are encoded as untrusted JSON
data. This limits instruction mixing; it does not guarantee judge resistance to
adversarial content. Malformed output, admission failure, timeout or provider
failure accepts the existing answer and increments status counters. Deterministic
hard failures are never overridden by a judge. `on_uncertain=judge` is inert while
`judge_mode=off`. Admins must explicitly enable judging and select an allowed alias.

| Tenant setting | Default | Accepted values |
| --- | --- | --- |
| cascade_mode | off | off, shadow, on |
| cascade_max_escalations | 1 | 0–2 |
| on_uncertain | accept | accept, escalate, judge |
| judge_mode | off | off, uncertain, sampled |
| judge_sample_rate | 0.01 | 0–1 |
| judge_model | null | Enabled, tenant-allowed registry alias when judge is enabled |
| judge_max_per_minute | 2 | 0–1000; zero disables calls |
| judge_timeout | 10 | More than 0, at most 60 seconds |
| quality_sampling_rate | 1 | 0–1 |
| cascade_adaptive_bypass | false | Boolean |

Adaptive bypass, when explicitly enabled, tracks tenant/task/tier escalation EWMA
in process. After 20 observations, rate above 0.8 bypasses the cheap tier for a
60-second cooldown. The map is bounded to 4096 keys and is inert when disabled.
The unknown target-latency estimate is conservatively 100 ms until health EWMA
exists. An escalation uses the original request deadline and one atomic top-up
when accounting limits are configured; no admission Redis calls are added to the
accept path. A top-up refusal preserves the cheaper answer. Fail-open initial
admission cannot authorize an escalation against configured limits. If all limits
and budgets are disabled, no reservation/top-up is necessary.

Response headers are heuristic signals, not correctness promises:
`X-Gateway-Cascade`, `X-Gateway-Cascade-Steps`, `X-Gateway-Quality-Verdict` (first
answer), and route headers describing the served tier/model. The cascade header
reports none, accepted, escalated, escalation_blocked,
escalation_skipped_deadline, skipped_streaming, skipped_tools or disabled.
Step rows record would_escalate in shadow mode; shadow never calls a higher tier.
Explicit models and multiple choices use the header value `none` and keep their
specific skip reason in request logs. Evaluated cache hits report `none`, zero
new steps, and the stored final accepted verdict. Their request log reuses that
summary without recording a new evaluation latency or judge call.
Streaming cache hits retain `skipped_streaming`. Shadow mode uses `none` while
recording its decision. Requests already at the highest eligible tier are still
evaluated inline to protect the strict evaluated cache namespace; their step
records `no_higher_tier`, and no quality escalation occurs. Failed higher-tier
execution is recorded in the existing attempt table; step rows describe responses
that were actually produced and evaluated.
`X-Gateway-Cascade-Control: off` disables cascading for one request. It cannot
force-enable tenant settings. Only deterministic-accepted final responses without
a judge rejection are cached; uncertain, rejected and evaluator-error final responses skip storage even
when returned fail-open. Profiles also include judge alias/rate/timeout/limits,
escalation cap and adaptive flag, conservatively separating these configurations.

Admin APIs (ADMIN_TOKEN required): PATCH `/admin/tenants/{id}/quality`, POST
`/admin/quality/evaluate`, GET `/admin/quality/stats`, GET `/admin/cascade/stats`.
Stats cover 30 days with optional `tenant_id`, exclude content and expose queue
drops, heuristic pass/uncertain rates, failed checks, latency percentiles, judge
usage/agreement, outcomes, reasons and discarded costs. Added provider latency
excludes evaluation/admission time. The online notional baseline uses configured
highest-tier prices and final-answer tokens; it is an estimate, not measured
counterfactual savings. Offline strategies use observed per-tier fixture costs.
Request logs retain the original RouteDecision; served-tier headers use separate
provenance. Judge agreement compares each judged candidate's own deterministic
verdict, excludes uncertain comparisons, and includes its comparison sample size.
Evaluator-error fail-open accepts are counted as failures, not heuristic passes.

Bash:

```bash
uv run --directory backend --frozen alembic upgrade head
curl -X PATCH "$BASE/admin/tenants/$TENANT_ID/quality" \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"cascade_mode":"on","on_uncertain":"accept","judge_mode":"off"}'
curl "$BASE/admin/quality/stats?tenant_id=$TENANT_ID" -H "Authorization: Bearer $ADMIN_TOKEN"
curl "$BASE/admin/cascade/stats?tenant_id=$TENANT_ID" -H "Authorization: Bearer $ADMIN_TOKEN"
curl -X POST "$BASE/admin/quality/evaluate" -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"Calculate 2+3"}],"response_text":"6"}'
```

PowerShell:

```powershell
uv run --directory backend --frozen alembic upgrade head
$headers = @{Authorization="Bearer $env:ADMIN_TOKEN"}
$body = @{cascade_mode='on'; on_uncertain='accept'; judge_mode='off'} | ConvertTo-Json
Invoke-RestMethod "$env:BASE/admin/tenants/$env:TENANT_ID/quality" -Method Patch `
  -Headers $headers -ContentType 'application/json' -Body $body
Invoke-RestMethod "$env:BASE/admin/quality/stats?tenant_id=$env:TENANT_ID" -Headers $headers
Invoke-RestMethod "$env:BASE/admin/cascade/stats?tenant_id=$env:TENANT_ID" -Headers $headers
$body = @{messages=@(@{role='user'; content='Calculate 2+3'}); response_text='6'} | ConvertTo-Json -Depth 8
Invoke-RestMethod "$env:BASE/admin/quality/evaluate" -Method Post `
  -Headers $headers -ContentType 'application/json' -Body $body
```

Escalation adds latency and cost. Quality monitoring is heuristic and can produce
false positives and miss wrong answers. The final tier is returned without gating.
Failure-based executor fallbacks remain independent from quality escalation.

Offline fixture evaluation (the same commands work in bash and PowerShell):

```sh
uv run --directory backend --frozen python -m app.eval.evaluate_cascade --split dev --out eval/reports/cascade/dev.json
uv run --directory backend --frozen python -m app.eval.evaluate_cascade --split test --out eval/reports/cascade/test.json
```

DEV is repeatable. TEST reserves an exclusive receipt before evaluation and checks
the frozen DEV fingerprint, settings, corpus, outputs, evaluator/routing code and
lexicons. The TEST command intentionally refuses after its first run; do not
change receipt paths to rescore the same held-out data or tune on TEST. The
committed fixture has 80 original generator prompts, preserving Phase 8 group IDs
and 40/16/24 train/dev/test membership. Outputs are fabricated, not model results.
The oracle knows external verifier labels; the runtime evaluator never sees them.
The evaluator is called before labels are joined. Failure-type classification is
independent of evaluator predictions, using strict numeric/choice/JSON shape
parsing, empty/truncated output and repeated-token detection. This taxonomy is
itself limited; it does not turn verifier labels into general correctness claims.

Real collected-data DEV, then TEST once after reviewing DEV:

```sh
uv run --directory backend --frozen python -m app.eval.evaluate_cascade --corpus eval/data/routing/corpus.jsonl --results eval/data/routing/results.jsonl --models models.yaml --engine ml --artifact eval/data/routing/artifact.json --selection eval/reports/cascade/real-selection.json --out eval/reports/cascade/real-dev.json
uv run --directory backend --frozen python -m app.eval.evaluate_cascade --corpus eval/data/routing/corpus.jsonl --results eval/data/routing/results.jsonl --models models.yaml --engine ml --artifact eval/data/routing/artifact.json --selection eval/reports/cascade/real-selection.json --split test --test-receipt eval/reports/cascade/real-test-receipt.json --out eval/reports/cascade/real-test.json
```

These commands make **zero provider calls**. Costs include discarded generations.
Reports include six strategies, category breakdowns, sample sizes, Wilson pass/
recall/false-reject intervals and paired bootstrap quality ratios. Inspect
`detection.failure_type:well_formed_wrong.missed_wrong_fraction` explicitly; a
high heuristic pass rate cannot establish answer correctness. Real results remain
**PENDING** until complete collected data exists.

Optional judge collection (start with a dry run; bash and PowerShell):

```sh
uv run --directory backend --frozen python -m app.eval.evaluate_judge --judge-model YOUR_ALLOWED_ALIAS --n 20 --max-calls 5 --daily-cap 20 --rpm 2 --tpm 2000 --dry-run
uv run --directory backend --frozen python -m app.eval.evaluate_judge --judge-model YOUR_ALLOWED_ALIAS --n 20 --max-calls 5 --daily-cap 20 --rpm 2 --tpm 2000
```

Set `GATEWAY_TENANT_KEY` in the environment; never put it in arguments. Add
`--corpus`, `--results`, `--models` for real data. The tool samples DEV only,
resumes by candidate identity, bypasses caches, paces RPM/TPM, and applies the
Phase 8 shared daily ledger and per-run call cap to every HTTP retry. Keep one
collector per provider account/ledger. Use a tenant with `judge_mode=off` during
judge collection to avoid additionally judging these explicit model requests.
Twenty calls at 2 RPM take at least ten minutes, longer if TPM or retries bind;
the dry run gives the actual selected count/token/time estimate. Five calls take
at least 2.5 minutes at 2 RPM. Provider-internal retries can add upstream attempts;
gateway limits/budgets still apply. Review DEV judge agreement, incremental recall
over deterministic checks, malformed/failure counts and notional cost before
spending more free-tier quota. No real judge calls are part of qualification.

Paste back: DEV strategy tables, detection by failure type and category (including
sample sizes/intervals), the missed well-formed-wrong fraction, judge dry-run
estimate if considering it, and the final TEST report/receipt after the frozen
run. Keep raw prompts/answers private and share aggregate reports first.

Mock benchmark reproduction uses native Linux container storage (Topology A),
default timeouts, one API worker and no simultaneous tests/load generators. It
makes **zero real-provider calls**. The complete harness makes 9,200 measured local
chat HTTP requests plus variable readiness probes and admin/drain calls. Readiness
requires healthy reservation accounting; all probes are retained in raw JSON.
CPU runs use 10,000
responses at each of 100, 1,000 and 20,000 characters, then a separate instrumented
pass per check. Allow roughly 5–15 minutes depending on the machine. Total CPU
latency intervals use 200 percentile-bootstrap resamples with seed 42; paired
overhead uses five alternating pairs and Student-t intervals on paired trial
means. Neither method establishes a worst-case bound.

Common setup (bash and PowerShell, repository root):

```sh
docker compose up --detach --wait postgres redis redis-cache
docker compose --profile test build tests
git archive --format=tar --output=backend/phase8-baseline.tar 7ddb423 backend
docker compose run --detach --no-deps --name llm-gateway-9-bench --entrypoint sleep tests infinity
docker exec llm-gateway-9-bench mkdir -p /tmp/current /tmp/previous
docker cp backend/app llm-gateway-9-bench:/tmp/current/
docker cp backend/scripts llm-gateway-9-bench:/tmp/current/
docker cp backend/models.yaml llm-gateway-9-bench:/tmp/current/
docker cp backend/phase8-baseline.tar llm-gateway-9-bench:/tmp/phase8.tar
docker exec llm-gateway-9-bench tar xf /tmp/phase8.tar -C /tmp/previous
```

The tests service expects `gateway_test` to exist. On a fresh database, create it
once with `docker compose exec -T postgres createdb -U gateway gateway_test`; skip
that command if it already exists. Use the configured Compose database credentials
if they differ from the development defaults.

Enable the vector extension in that database before benchmarking (bash or
PowerShell, using the configured database user):

```sh
docker compose exec -T postgres psql -U gateway -d gateway_test -c "CREATE EXTENSION IF NOT EXISTS vector"
```

Bash:

```bash
docker exec -w /tmp/current llm-gateway-9-bench /app/.venv/bin/python -m scripts.benchmark_quality --baseline /tmp/previous/backend --revision "$(git rev-parse HEAD)" --output /tmp/quality-raw.json
```

PowerShell:

```powershell
docker exec -w /tmp/current llm-gateway-9-bench /app/.venv/bin/python -m scripts.benchmark_quality --baseline /tmp/previous/backend --revision (git rev-parse HEAD) --output /tmp/quality-raw.json
```

Then, in either shell:

```sh
docker cp llm-gateway-9-bench:/tmp/quality-raw.json backend/eval/reports/cascade/reproduction.json
docker rm --force llm-gateway-9-bench
```

`--part cpu|paired|escalation` selects a stage. Escalation trials use 10%, 30%,
60% scripted bad-answer mixes and paired cheap-only controls. Added wall latency
includes scheduling/queue variation; provider latency and top-up Redis wait are
reported separately. Trials retain all observations, statuses, Redis command
details, queue-drop counters and validity flags. Cost comparisons use configured
notional prices and observed final-answer tokens, including discarded generations
in cascade totals. Real-model results remain pending developer collection.

Deferred to later phases: observability (10), dashboard (11), system benchmarking
(12). Streaming cascades, generated-code execution, reward models and human review
UI are out of scope.
