# LLM Gateway

LLM Gateway is a self-hostable OpenAI-compatible API and operator console for routing chat requests across model providers. It gives one service responsibility for tenant access, admission limits, provider retries and fallback, caching, request accounting and operations visibility.

The repository includes a deterministic mock mode. You can run and demonstrate the gateway without provider credentials, paid APIs, or external model calls.

## Features

- OpenAI-compatible chat completions and streaming.
- OpenAI, Gemini, Groq and mock provider adapters. OpenAI-compatible services can use the OpenAI adapter with a configured base URL.
- Per tenant API keys, model allowlists, rate limits, monthly budget thresholds, cache and routing policies.
- Bounded retries, provider health tracking, deployment balancing, circuit breakers and ordered fallback.
- Exact response caching, generation based invalidation, freshness controls, and separately opted in semantic caching.
- Rules based automatic model routing. ML routing is available only as an experimental opt in.
- Deterministic quality checks, optional cascading, and an optional provider judge. Cascading is limited to eligible non-streaming automatic requests.
- Prometheus metrics, structured logs, rollups, savings estimates and an authenticated administrator dashboard.

Semantic cache serving stays off by default. Its held out false hit rate was 2.08% against a 1% target. Routing and cascade quality on real providers has not been qualified. Mock costs and savings are synthetic or notional and do not describe a provider bill.

## Architecture

```mermaid
flowchart LR
  Client[OpenAI compatible client] --> API[FastAPI gateway]
  Admin[Administrator browser] --> BFF[Next.js dashboard BFF]
  BFF --> API
  API --> Auth[Tenant auth and admission]
  Auth --> Route[Rules router and eligible cascade]
  Route --> Exec[Retries, health, balancing and fallback]
  Exec --> Providers[OpenAI, Gemini, Groq or MockProvider]
  API --> Exact[(Redis exact cache)]
  API --> Semantic[(PostgreSQL pgvector, optional)]
  Auth --> Budget[(Persistent Redis limits and reservations)]
  API --> DB[(PostgreSQL request and admin records)]
  DB --> Rollup[Usage rollups]
  API --> Metrics[Prometheus metrics]
  Metrics --> Dash[Prometheus and Grafana]
```

The gateway uses FastAPI, Pydantic, SQLAlchemy async, PostgreSQL with pgvector, Redis, Next.js, React and TypeScript. The dashboard calls the API through server components and a same-origin backend-for-frontend. Browser JavaScript does not receive the administrator bearer token.

## Quick start

Requirements: Docker Desktop with the Linux engine, Docker Compose, and a terminal. The commands create a fresh `llm-gateway` development stack using the repository's mock model configuration. They do not require `.env` provider keys.

**Bash**

```bash
export WITH_SEMANTIC=false
docker compose up -d --build --wait
docker compose exec -T api alembic upgrade head
docker compose exec api python -m app.cli create-admin --username administrator
docker compose --profile dashboard up -d --build --wait
```

**PowerShell**

```powershell
$env:WITH_SEMANTIC = 'false'
docker compose up -d --build --wait
docker compose exec -T api alembic upgrade head
docker compose exec api python -m app.cli create-admin --username administrator
docker compose --profile dashboard up -d --build --wait
```

The admin command prompts for a password. Open [http://localhost:3100](http://localhost:3100) and sign in. There are no default credentials. The API health endpoints are `http://localhost:8000/healthz` and `http://localhost:8000/readyz`.

For the guided mock walkthrough, including tenant and key creation, caching, routing, fallback, limits, invalidation, request history, synthetic savings and monitoring, see [docs/demo-guide.md](docs/demo-guide.md).

## API example

Create a tenant and one-time API key in the dashboard. The key is displayed once. Set `GATEWAY_TENANT_KEY` in your shell, then call the mock alias:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_TENANT_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"mock-echo","messages":[{"role":"user","content":"Reply with hello."}]}'
```

PowerShell:

```powershell
$body = @{model='mock-echo'; messages=@(@{role='user'; content='Reply with hello.'})} | ConvertTo-Json -Depth 5
Invoke-RestMethod http://localhost:8000/v1/chat/completions -Method Post `
  -Headers @{Authorization="Bearer $env:GATEWAY_TENANT_KEY"} -ContentType 'application/json' -Body $body
```

Streaming uses the OpenAI `stream: true` request field and returns server-sent events. See [OpenAPI](docs/openapi.json) for the full contract and [examples](examples/) for a client sample.

## Providers, routing and caching

Provider aliases and deployment settings live in `backend/models.yaml`. OpenAI, Gemini and Groq credentials are read by environment variable name. Never place provider credentials in the model registry. Mock aliases need no credentials and can script deterministic failures and outputs.

`auto` routing is tenant controlled and uses enabled, allowed aliases that satisfy the request's context and capability needs. Rules routing is the qualified default. ML routing is unqualified. Provider retries and fallback apply within the selected model chain; quality cascade escalation is separate and can request a higher eligible tier after deterministic checks reject or mark an answer uncertain. The optional judge is off by default. See the [routing runbook](docs/routing-runbook.md) and [cascade runbook](docs/cascade-runbook.md).

Exact caching is the supported cache path. Tenant, model and tag generation bumps provide an invalidation barrier across workers. Exact request deletion remains best effort around concurrent stores. Semantic cache serving requires an explicit tenant opt in and semantic dependencies; keep it disabled for the supported profile. See the [operations runbook](docs/operations-runbook.md) for cache operations and limits.

## Dashboard

The console covers Overview, Insights, Tenants, API Keys, Limits and Budget, Cache, Routing and Quality, Models and Providers, Requests, Audit, Account and System. Screenshots and the browser verification guide are in [docs/dashboard.md](docs/dashboard.md#screenshots). Demo tenants and synthetic analytics are marked in the UI. Savings compare configured or snapshotted notional baselines with recorded cost; they are not a claim of real money saved.

## Testing and CI

Backend checks use the disposable PostgreSQL and Redis services in Compose. From the repository root:

```bash
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests scripts ../examples
uv run --directory backend --frozen python -m scripts.export_openapi --check
uv run --directory backend --frozen pytest
```

The dashboard workflow runs lint, TypeScript, unit tests, production build, bundle scanning and Compose backed Playwright accessibility checks. GitHub Actions runs backend validation on Python 3.11, 3.12 and 3.13, offline routing evaluation, combined coverage, dashboard CI and deterministic performance tooling checks. Comprehensive performance qualification is **deferred: developer measures manually**. Existing performance reports are experimental, synthetic and hardware specific. Their results do not establish deployment capacity or a production SLO.

## Documentation

- [Architecture](docs/architecture.md)
- [Guided demo](docs/demo-guide.md)
- [Production deployment](docs/production-deployment.md)
- [Security boundaries](docs/security.md)
- [Operations runbook](docs/operations-runbook.md)
- [Routing evaluation](docs/routing-runbook.md)
- [Quality cascade evaluation](docs/cascade-runbook.md)
- [Performance evidence and limitations](backend/eval/reports/performance/qualification.md)
- [Release readiness and blockers](backend/eval/reports/hardening/release-readiness.md)

## Known limitations

- Monthly hard budgets are admission thresholds. A request admitted below the threshold can overshoot it when it settles.
- Usage and quality queues are best effort. A dependency outage can drop records that have not persisted.
- Failed provider attempts with unavailable usage are unknown charges, not verified zero cost.
- Request-scope cache deletion can race an in-flight store. Use generation invalidation when old responses must become unreachable.
- Semantic serving and ML routing remain experimental. Real model, provider interoperability, cascade quality and judge evaluation remain pending.
- Residual base-image vulnerabilities remain. This portfolio project is not a production-security certification; review the [security report](docs/security.md) and [deployment restrictions](docs/production-deployment.md) for an intended environment.

## License and release

See [CHANGELOG.md](CHANGELOG.md) for project milestones. The release candidate remains subject to exact revision validation and review; this repository does not publish a release automatically.

## Phase history and detailed references

The following maintained project history and operational reference material predates this release overview.

## Phase 12A system hardening

- [Qualification report](backend/eval/reports/hardening/qualification.md)
- [Previous qualification audit](backend/eval/reports/hardening/previous-phase-audit.md)
- [Security boundaries](docs/security.md)
- [Operations runbook](docs/operations-runbook.md)
- [Production-oriented Compose deployment](docs/production-deployment.md)

## Phase 11 admin console

Start the dashboard from the repository root. Its production session cookie is
Secure. Use `http://localhost:3100` for local testing and terminate TLS in front
of the console in a deployed environment. Set `DASHBOARD_ORIGIN` to the exact
public origin, including its port when applicable.

Bash:

```bash
export WITH_SEMANTIC=false
docker compose --profile dashboard up -d --build
docker compose exec api alembic upgrade head
docker compose exec api python -m app.cli create-admin --username administrator
```

PowerShell:

```powershell
$env:WITH_SEMANTIC = 'false'
docker compose --profile dashboard up -d --build
docker compose exec api alembic upgrade head
docker compose exec api python -m app.cli create-admin --username administrator
```

The CLI prompts twice for a password of at least 12 characters. Open
http://localhost:3100 and sign in with that account. There are no default
dashboard credentials.

```mermaid
flowchart LR
    B[Admin browser] -->|Login or verified mutation| N[Next.js route handlers]
    B -->|Page navigation| S[Next.js server components]
    N -->|Login and bearer-authenticated mutations| A[Gateway admin API]
    S -->|Bearer-authenticated reads| A
    N -->|HttpOnly Strict session cookie| B
    A --> D[(Admin sessions, audit, and usage rollups)]
```

The dashboard uses backend-owned sessions. Scripts that use the static admin
token can continue to invoke the gateway directly. Mutations require a matching
origin and double-submit CSRF token. Admin responses use a nonce-based script
policy and are served without shared caching. Request details use the gateway's
metadata-only projection.

Overview refreshes every 30 seconds while visible and shares a 10-second
server-side snapshot across admins. Set `DASHBOARD_POLL_SECONDS` to a larger
whole number to slow the refresh. Overview and Insights charts show the UTC
range returned by the gateway, including in their data tables.

Savings compare actual cost with a notional baseline priced at the first enabled
model in the highest tier available to each tenant. Total savings are baseline
cost minus actual cost, including cascade and judge usage. The displayed
percentage divides savings by the baseline and is unavailable for a zero
baseline.

See the [dashboard guide](docs/dashboard.md) for demo traffic, validation
commands, observability links, and known contract gaps.
[See screenshots of the main pages](docs/dashboard.md#screenshots). The
gateway can seed an isolated Compose stack with synthetic requests and
hourly rollups. Run this from the repository root in bash or PowerShell
after applying migrations.

```sh
docker compose exec api python -m app.cli demo-data
```

Savings details show the baseline coverage and price source. Overview and
System show the last completed rollup. Set `DASHBOARD_ROLLUP_INTERVAL_SECONDS`
to change the Compose worker's 60-second cadence.

Tenant portal and provider-key editing are deferred to later phases.

Phase 10 adds bounded Prometheus metrics, request stage timing, correlated JSON
logs, SLO alerts, and six provisioned Grafana dashboards. See the
[observability guide](docs/observability.md), [SLO definitions](docs/slo.md), and
[qualification evidence](backend/eval/reports/observability/qualification.md).
The admin dashboard application remains Phase 11; k6 and hardening remain Phase 12.

From the repository root, bash:

```bash
export GRAFANA_ADMIN_PASSWORD="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
WITH_SEMANTIC=false docker compose --profile observability up -d --build
```

PowerShell:

```powershell
$env:GRAFANA_ADMIN_PASSWORD = python -c 'import secrets; print(secrets.token_urlsafe(32))'
$env:WITH_SEMANTIC = 'false'
docker compose --profile observability up -d --build
```

Keep the generated password in a password manager. Grafana is at
http://localhost:3000 (user `admin`); Prometheus is at http://localhost:9090.
Initialize a fresh database with `docker compose exec api alembic upgrade head`.
Stop without removing volumes with `docker compose --profile observability down`.

The
[Redis carry-over notes](docs/observability.md) describe infrastructure-error
classification, escalation fail modes and counters-Redis durability settings.
Infrastructure failure during cascade top-up follows `REDIS_FAIL_OPEN` (default
true); unreserved escalations return `X-Gateway-Cascade: escalated_unreserved`
and retain that outcome in request logs. Limit and hard-budget refusals still
block escalation. The default 25 ms Redis timeout is unchanged.

Capture content-free Redis evidence from the repository root (bash or PowerShell):

```sh
docker compose up -d postgres redis redis-cache
uv run --directory backend --frozen python scripts/redis_evidence.py --output eval/reports/observability/redis-before.json
```

Phase 9 adds quality evaluation and non-streaming cascading.
Quality evaluation is **not a correctness guarantee**. Deterministic checks miss
well-formed wrong answers; no real-provider quality results are claimed.

The runtime includes deterministic evaluation, tenant quality settings, quality
cascades through the existing executor, atomic incremental reservations, total
step billing, bounded background monitoring, an optional judge (off by default),
scripted mock outputs, and admin evaluation/statistics APIs. The offline tools
simulate six strategies on committed synthetic fixtures and protect the held-out
split. See the [cascade runbook](docs/cascade-runbook.md) for the checks table,
configuration reference, exact bash/PowerShell commands, privacy implications,
accounting, cache design and limitations. See the
[qualification report](backend/eval/reports/cascade/qualification.md) for acceptance
evidence, paired mock benchmarks and raw artifacts. Earlier Phase 8 results below
remain historical. Real-model cascade and judge results are **PENDING**.
The final mock benchmark includes an invalid 10% escalation trial after measured
Redis errors; the report retains it and separates it from valid results.

```mermaid
flowchart LR
  R[Route non-streaming auto] --> A[Reserve routed step]
  A --> C[Strict-profile cache lookup]
  C -->|miss| E[Execute with retries and failure fallback]
  E --> Q[Deterministic quality checks]
  Q -->|accepted| S[Serve final answer]
  Q -->|reject or configured uncertain| B{Deadline, cap, atomic top-up}
  B -->|allowed| H[Execute next eligible tier]
  H --> Q
  B -->|blocked or final tier| S
  C -->|hit; no evaluation| S
```

Any hard failure rejects; a soft failure yields uncertain; passing and skipped
checks accept. Uncertain defaults to accept. Refusal detection is recorded and
neutral by default. The final tier is returned without gating. The score is a
heuristic check-pass fraction, not a probability of correctness.

| Check | Severity |
| --- | --- |
| Empty output; unrequested truncation | Hard |
| Repeated n-grams, token loops and lines | Soft, hard above the high threshold |
| Language/script mismatch | Soft |
| Refusal boilerplate | Soft, neutral by default |
| Requested JSON and supported bounded JSON schemas | Hard |
| High-confidence explicit counts, labels and keywords | Hard |
| Multiple choice, classification, code/JSON syntax and numeric presence | Hard |
| Strict arithmetic self-check | Hard |
| Extreme detail/brevity mismatch | Soft |

No model-generated code is executed. All checks scan at most 20,000 characters.
Streaming requests, tools/function calls, multiple choices and explicit models
never cascade. They receive sampled post-hoc checks in a bounded queue; the
default deterministic sampling rate is 1.0. `X-Gateway-Cascade-Control: off` can
disable cascading, never force-enable it. Shadow mode records would-escalate
decisions and serves the routed answer.

Tenant quality defaults: `cascade_mode=off`, `cascade_max_escalations=1`,
`on_uncertain=accept`, `judge_mode=off`, `judge_sample_rate=0.01`,
`judge_model=null`, `judge_max_per_minute=2`, `judge_timeout=10`,
`quality_sampling_rate=1`, `cascade_adaptive_bypass=false`. Change these through
`PATCH /admin/tenants/{id}/quality` with ADMIN_TOKEN. The optional judge sends
both prompt and answer to its configured provider, uses tenant limits/budgets,
bypasses caches, parses strict JSON, and fails open on failure or timeout.

`request_logs.cost` totals completed generations, including discarded answers,
plus judge calls. `cost_final_step` and `cost_cascade_overhead` separate served and
discarded generation cost; judge cost is in `judge_calls`. The response's `usage`
describes the final answer only. Cascades use the original request deadline, and
top-up refusal serves the cheaper answer. Accept paths add no admission Redis
calls. Actual performance and confidence intervals must be measured, not assumed.

`X-Gateway-Cascade`, `X-Gateway-Cascade-Steps` and
`X-Gateway-Quality-Verdict` describe this request's behavior and first deterministic
verdict. Route headers describe the served tier/model. Evaluated cache hits use
the stored final verdict, report zero new cascade steps, and skip evaluation.
Monitoring and report pass rates are heuristic signals, not correctness guarantees.

Admin APIs also include `POST /admin/quality/evaluate` (deterministic only, no
provider calls/content logs), `GET /admin/quality/stats`, and
`GET /admin/cascade/stats`. Migration `0010` is reversible and adds tenant controls,
request summaries, cascade-step and judge-call tables, and cache provenance.

Limitations include missed well-formed wrong answers, English-oriented prompt
heuristics, a bounded safe subset of JSON Schema, judge mistakes/injection risk,
and extra latency/cost when escalating. Deferred to later phases: dashboard
(11) and system benchmarking (12). Streaming cascades, learned
evaluators, executing generated code and human review UI remain out of scope.

The Phase 9 cache namespace is `cache:v3:<tenant UUID>:<SHA256>`. For `auto`,
both exact keys and semantic context fingerprints include the effective routing
policy and the raw tier hint (including ignored hints, conservatively). Requests
with different policies or hints cannot reuse answers across those namespaces.
Keys also include a strict `quality_profile` component (`unevaluated` for requests
without cascade evaluation). Evaluated profiles encode cascade enablement,
cascade acceptance version, evaluator version, `on_uncertain`, and judge mode;
profiles never share answers. This deliberately
avoids claiming that one heuristic evaluation profile subsumes another. The key
bump makes previous exact entries unreachable. Explicit-model unevaluated
semantic contexts retain their existing compatibility.
Only a final deterministic-accepted answer without a judge rejection or evaluator
error enters the evaluated cache. A rejected answer returned because escalation
stops remains uncached.

Validation commands work in bash and PowerShell from the repository root:

```sh
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests scripts ../examples
uv run --directory backend --frozen pytest
```

The following Phase 8 qualification record is historical.

Phase 8 adds opt-in CPU-only routing with rules as the default. Branch:
`phase8-intelligent-routing`; Phase 7B benchmark baseline: `2f0d380`.
Versioned lexicons and policy thresholds live in `backend/app/routing/data/rules_v1.json`.
The shared extractor supplies engineered features and stable hashed word unigrams
and bigrams to offline training and pure-Python sparse logistic inference.
Real-output collection, real training and real evaluation remain pending the developer run.

Final paired mock measurements: auto difference **-1.66 ms** (95% interval
[-11.65, 8.34] ms), explicit/off **+4.84 ms** ([-6.48, 16.17] ms), with Redis
unchanged at two calls/request. Rules p95 is **47.93 µs**, bootstrap ML p95
**198.82 µs**, over 10,000 decisions each. See the
[qualification report](backend/eval/reports/routing/qualification.md),
[raw observations](backend/eval/reports/routing/benchmark.json.gz), and
[verification record](backend/eval/reports/routing/verification.json) for checks
and hosted CI status. Intervals describe this session, not a worst-case bound.

Hosted CI passes Python 3.11/3.12/3.13 (**1,788 tests per runtime**), Compose,
offline sklearn parity/training and combined coverage. Combined coverage is
**99.9853%**, with 100% on every new routing/evaluation module. The latest local
Python 3.11 full run passes 1,787 tests, supplemented by 653 focused routing checks.

See [the routing runbook](docs/routing-runbook.md) for exact bash and PowerShell
commands, corpus adapter, collection estimates, evaluation protocol, rollout,
API examples and deferred work. The committed ML artifact is an untrained
conservative bootstrap, with empty quality metrics; it is not evidence of real
model performance. Compatible three-tier ML configurations choose powerful until
a developer-trained artifact is installed. Incompatible artifacts use rules.

```mermaid
flowchart LR
    A[Authenticate] --> R[Route auto / compute shadow]
    R --> B[Admission: selected alias and fallback prices]
    B --> C[Cache: auto plus routing policy version]
    C --> E[Existing selector, deployments, retries and fallbacks]
```

Routing defaults to `off`. Admins use `PATCH /admin/tenants/{id}/routing` with
`mode` (`off|shadow|on`), `policy` (`cost|balanced|quality`), `default_tier`
(`small|medium|powerful`) and `engine` (`rules|ml`). `on` offers `auto` in
`/v1/models`; explicit model requests retain their behavior. Shadow mode logs
only decision metadata and suppresses body logging. `GET /admin/routing/config`,
`GET /admin/routing/stats` (last 30 days, optional `tenant_id`) and
`POST /admin/routing/simulate` are ADMIN_TOKEN protected. Simulation accepts
`{tenant_id,messages,params,policy}` and makes no provider calls or content logs.

`X-Gateway-Route-Policy` and `X-Gateway-Route-Tier` override defaults when valid
and allowed. Ignored hints return `X-Gateway-Route-Hint: ignored`. Routed responses
include `X-Gateway-Route-Tier`, `X-Gateway-Route-Model`, `X-Gateway-Route-Reason`
and `X-Gateway-Router-Version`. Model capabilities `supports_tools` and
`supports_json_mode` default false; `routing` defaults true and `route_priority`
defaults zero (lower first, then alias). Context, tools and JSON requirements
filter candidates before scoring. Missing capabilities produce HTTP 400.

`auto` uses its alias and `routing-policy-v1` for cache identity, independently
of the selected model. Repeat requests can reuse an older answer after a new
route decision until TTL expiry, invalidation or a policy-version bump. Bump the
version when changing routing rules, prices, model mappings or ML artifacts if
old answers should stop hitting. Admission still uses the newly routed model's
candidate chain before lookup. The response route headers describe that decision,
which may differ from the model that produced an existing cached answer.

Offline commands (bash and PowerShell, from the repository root):

```sh
uv run --directory backend python -m app.eval.build_routing_corpus --out eval/data/routing/corpus.jsonl
uv run --directory backend python -m app.eval.collect_routing_data --corpus eval/data/routing/corpus.jsonl --tiers small,medium --out eval/data/routing/results.jsonl --max-calls 20 --rpm 2 --tpm 2000 --daily-cap 20 --dry-run
uv run --directory backend --group eval python -m app.eval.train_router --corpus eval/data/routing/corpus.jsonl --results eval/data/routing/results.jsonl --tiers small,medium --out eval/data/routing/artifact.json
```

Collection always goes through the gateway with an explicit per-tier alias,
temperature zero and cache bypass. `--tier-model small=alias` can be repeated.
Both every HTTP attempt and retries count toward `--max-calls` and `--daily-cap`.
Keep the same `--daily-state` ledger across batches sharing a provider account;
run one collector at a time. Interrupted successful results are skipped by
`(prompt_id,tier,model)`. Keep raw outputs private; `eval/data/routing/` is ignored.
The default corpus has 640 original English prompts, ten phrasing groups per
category, and 320/128/192 train/dev/test prompts. Imported JSONL uses the same
`id,group_id,category,difficulty,messages,verifier,metadata` fields. Verifiers support
exact, numeric tolerance, multiple choice, JSON fields, constraints and regex.
Regex specs are trusted local inputs. Model-generated code is never executed.
Only the generator executes its own fixed snippet template to compute answers.
Constraint and regex checks are labeled weak; their results cannot establish
general answer quality. Synthetic tasks, English-only lexicons and notional
free-tier prices limit conclusions. Real-output training/evaluation is pending.

Phase 7B adds cache generations, audited invalidation APIs, tenant-scoped tags,
English freshness rules and bounded TTL policy. The last complete local suite passed 1,133
tests with 99.9827% coverage; final focused checks pass. Final-build exact-hit paired overhead is +13.70 ms, with a wide
95% interval [-25.42, 52.82] ms; the few-millisecond overhead target is not established.
Hosted CI passes Python 3.11/3.12/3.13 and Compose (1,135 tests per runtime). Final-build paired timing is measured on `0938cb5`. See [the qualification report](backend/eval/reports/phase7b/phase7b.md)
and [implementation and usage](#phase-7b-implementation-progress). Phase 7A's
semantic quality limitations below remain unchanged.

## Phase 7A qualification history

Phase 7A's match guards, calibration, shadow mode and admin controls are implemented.
Qualification is **not a pass**: the frozen held-out evaluation exceeded the 1%
hard-negative false-hit target, and the saved scheduling trials missed the C5
completion and deadline targets. See [the qualification report](backend/eval/reports/phase7a.md)
and [held-out raw results](backend/eval/reports/test-final.json). Semantic caching
remains opt-in; use exact caching or shadow evaluation for rollout.

## Phase 7A scheduling changes

The Phase 6.1 admission estimator measured an entire batch as one text. An 80 ms
eight-text batch therefore contributed 80 ms instead of 10 ms. Admission shedding
also counted as a semantic circuit failure, amplifying conservative estimates into
long open intervals. The automatic CPU calculation was capped at two workers.

Scheduling now tracks milliseconds per text using a configurable median window
and clipped EWMA. Admission predicts worker availability and queued batch sizes;
the batch window overlaps running work. Cancelled/expired queued work is excluded.
Admission rejection releases probe slots without poisoning the circuit. Default
recovery probes use a fixed 100 ms cooldown. Successful sequential probes release
their slots, including when multiple successes are required. Worker sizing reserves
one available CPU, honors cgroup/affinity and intra-op threads, and caps at 32.

| Setting | Default | Meaning |
| --- | ---: | --- |
| `CACHE_SEMANTIC_MAX_WAIT_MS` | 120 | Embedding stage ceiling, bounded by overall remaining time |
| `CACHE_SEMANTIC_VECTOR_TIMEOUT_MS` | 50 | Vector stage ceiling |
| `CACHE_LOOKUP_TIMEOUT_MS` | 150 | Unchanged overall lookup deadline |
| `CACHE_EMBEDDING_ESTIMATOR_WINDOW` | 9 | Median window of measured per-text times |
| `CACHE_EMBEDDING_ESTIMATOR_ALPHA` | 0.5 | EWMA update weight |
| `CACHE_EMBEDDING_OUTLIER_FACTOR` | 3 | Maximum upward estimator multiplier |
| `CACHE_EMBEDDING_INITIAL_SERVICE_MS` | 10 | Initial per-text service estimate |
| `CACHE_EMBEDDING_PROBE_INTERVAL_MS` | 25 | Minimum interval between idle estimator recovery probes |
| `CACHE_SEMANTIC_GUARD_BACKOFF_FACTOR` | 1 | Cooldown multiplier; 2 restores exponential backoff |
| `CACHE_SEMANTIC_GUARD_COUNT_TIMEOUTS` | false | Whether capacity/deadline expiry also trips the infrastructure breaker |

`GET /admin/cache/stats` includes process-lifetime guard open-time fraction,
measured per-text samples, the estimated per-text EWMA, and predicted-deadline
shed counts. These are process-local diagnostics, not persisted aggregates.
Existing `.env` files override application defaults; update the cache settings
from `.env.example` when migrating from Phase 6.1, preserving your credentials.
The overall deadline still includes Redis and both stages, with the existing
10 ms scheduling margin; Python cancellation cannot prevent OS scheduling pauses.

Validation commands (bash and PowerShell):

```sh
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests scripts ../examples
uv run --directory backend --frozen pytest
```

The final local Linux suite passes **846 tests**, with five manual real-model tests
deselected and **99.9808%** application statement coverage, above the previous
99.9784% level. All application modules exceed the 90% coverage gate. Separate
cached-weight checks pass dev calibration reproduction, both verifier models'
dev-score reproduction, and two real-embedding checks; the optional ONNX check
was skipped. Ruff, formatting and strict mypy pass. Full commands and logs are
recorded in [verification.json](backend/eval/reports/verification.json). Hosted CI
remains unverified: the earlier push could not connect to GitHub and `gh` reported
no login. These local checks do not resolve the qualification failures below.

The completed qualification session used six 1,000-request probes and five
alternating pairs of 200 requests per build for each latency comparison. Runs used
Topology A, a mock provider, real embeddings, and no concurrent test workload.
Phase 6.1 measurements below remain historical.

| Concurrency | Before: completed / shed / timeout | After: completed / shed / timeout | After max lookup ms |
| ---: | ---: | ---: | ---: |
| 1 | 871 / 88 / 41 | 1,000 / 0 / 0 | 127.97 |
| 5 | 1 / 985 / 14 | 25 / 125 / 850 | 183.24 |
| 20 | 0 / 993 / 7 | 1 / 316 / 662 | 574.15 |

At C20, 979 requests reached the semantic stage; 21 did not. C5 and C20 exceeded
the 150 ms deadline plus 10 ms scheduling margin. C5 missed the 80% completion
target. Fixing batch accounting and circuit recovery admitted more work, but
sustained-load performance remains unresolved. The 18-CPU host selected 17 workers;
the archived direct worker control did not show an improvement from more workers.

| Paired workload | Mean difference ms | 95% interval ms |
| --- | ---: | ---: |
| C5 semantic misses vs Phase 5.1 | +143.88 | [105.11, 182.65] |
| C20 semantic misses vs Phase 5.1 | +157.45 | [147.45, 167.45] |
| Cache off vs Phase 6.1 | -3.88 | [-14.80, 7.05] |
| Exact hits vs Phase 6.1 | -1.80 | [-18.83, 15.23] |

Positive differences indicate slower requests. Both semantic miss comparisons
missed the 10 ms mean-overhead target; all 40 paired trials had zero client errors.
See [raw scheduling samples](backend/eval/reports/step0-final/),
[root-cause findings](backend/eval/reports/scheduling-findings.md), and the
[full qualification report](backend/eval/reports/phase7a.md) for mixed traffic,
category results, intervals and acceptance status.

### Synthetic safety dataset

`backend/eval/semantic_pairs.jsonl` contains 800 original synthetic English pairs:
240 positives, 480 hard negatives (40 in each of 12 categories), and 80 unrelated
negatives. Support, general knowledge, coding and business paraphrases each
contribute 60 positives. Labels are the boolean `should_hit` field. Templates are
grouped before splitting; the same paraphrase wording across domains shares a
group. Train/dev/test contain 400/160/240 pairs (50/20/30 percent). Positive to
negative balance is 30/70 percent in each split. Calibration's loader only accepts
train and dev. Integrity tests may inspect all labels and identifiers without
evaluating held-out predictions. Test predictions must be produced separately once
the selection is frozen. This small synthetic corpus cannot establish production
safety, and repeated slot substitutions are correlated samples.

Regeneration and integrity checks (bash and PowerShell):

```sh
uv run --directory backend --frozen python scripts/generate_semantic_pairs.py
uv run --directory backend --frozen pytest tests/test_semantic_dataset.py --no-cov
```

### English semantic match checks

```mermaid
flowchart LR
    E[Existing eligibility and exact lookup] --> L[Latin-script heuristic]
    L --> Q[Admission and embedding]
    Q --> V[Tenant-filtered nearest candidate]
    V --> C[Similarity at least candidate threshold]
    C --> G[Numbers ? entities ? order ? polarity ? qualifiers ? task ? code ? overlap]
    G --> A[Similarity at least accept threshold]
    A --> O[Optional bounded verifier]
    O --> D{Tenant mode}
    D --> H[Semantic: serve accepted hit]
    D --> S[Shadow: record outcome and call provider]
```

Checks run only above the candidate threshold, short-circuit at the first failure,
and load `app/services/data/match_guards_v1.json` at startup. Exact hits retain
their existing behavior. Migration `0006` adds nullable source user text to semantic
entries: matching requires the source prompt even when request-body logging is off.
Legacy semantic entries without source text miss safely; exact reads still work.

| Check | Conservative matching rule |
| --- | --- |
| Numeric | Normalized multisets of digit/word/ordinal quantities, currencies, percentages, units, ranges, dates, times and versions |
| Entity | Multisets of capitalized names, acronyms, quoted strings, URLs, emails, paths and code identifiers; identifiers retain case |
| Order/role | Ordered entity lists when comparison, direction or sequence cues occur, including transfer verbs |
| Polarity | Negation counts with nearby scope tokens, plus unchanged antonym lexicon tokens |
| Qualifier | Matching normalized audience/scope sets, including qualifier synonyms |
| Task | Matching intent classes and question types |
| Code | Matching fenced, inline or code-like spans after token/whitespace normalization; string contents retain whitespace |
| Overlap | Content-token Jaccard overlap at least 0.15 by default |

`CACHE_MATCH_GUARD_DISABLED` accepts a JSON array of check names, and
`CACHE_MATCH_GUARD_PROFILE` selects `strict` (all checks) or `numeric_only`.
Use strict for the calibrated policy; disabling checks changes its safety properties.
`CACHE_MATCH_GUARD_OVERLAP` configures the overlap floor. Rejections persist as
`guard_rejected:guard_numeric` (and corresponding check codes) in
`request_logs.cache_skip_reason`, in aggregate skip statistics and process counters.
`unsupported_language` skips semantic embedding; exact caching remains available.

The language heuristic checks Latin script, not actual language understanding.
These checks are English-oriented. Romanized non-English text, including Hinglish,
can pass the heuristic and is a known limitation. Alias extraction, negation scope
and task detection are heuristic; matching is not a guarantee of answer correctness.

The optional cross-encoder implements cancellable, bounded admission and always
misses when busy, failed or over budget. It runs only after similarity and all
checks pass. Models are installed through the optional `semantic` extra; default
CI neither imports Torch nor downloads models. Runtime requires local weights.
The dev evaluation compares Apache-2.0 candidates
[TinyBERT L2](https://huggingface.co/cross-encoder/ms-marco-TinyBERT-L2-v2) and
[MiniLM L2](https://huggingface.co/cross-encoder/ms-marco-MiniLM-L2-v2).
These are relevance models, so their scores are not equivalence probabilities.
Both remain disabled by default: dev guards already rejected every hard negative,
while either verifier lost paraphrase recall.

Verifier settings are `CACHE_VERIFIER_ENABLED` (false), `CACHE_VERIFIER_MODEL_PATH`
(local weights), `CACHE_VERIFIER_THRESHOLD` (0), `CACHE_VERIFIER_TIMEOUT_MS` (20),
`CACHE_VERIFIER_WORKERS` (1) and `CACHE_VERIFIER_QUEUE_SIZE` (8). These experimental
defaults are not an adoption recommendation. `.env.example` lists the current
guard, estimator and stage settings; the Phase 6.1 sections below are historical.

### Calibration and shadow operation

`python -m app.eval.calibrate` reads train/dev only. It caches similarities with
dataset-subset, model, library and weight hashes; stale cache identities fail clearly.
Train reports include each check's rejection precision, negative recall, ordered
pipeline contributions, ablations and timing. Dev sweeps thresholds from 0.80 to
1.00 in 0.005 steps, selecting maximum recall subject to a configurable observed
hard-negative false-hit rate (default 1%). Ties choose the higher threshold.
The candidate threshold is 0.80 and the frozen dev-selected accept threshold is
0.82. The runtime default and tenant override floor remain **0.95**, the
predeclared conservative fallback, because the held-out target was missed.
The fallback has not been re-evaluated on test; it is not a newly fitted threshold.
These are point estimates on synthetic data, not guarantees or certified
upper confidence bounds. Full distributions and sweeps are in
`backend/eval/reports/calibration-dev.json`.

| Dev configuration at accept threshold 0.82 | Paraphrases hit / total | Hard negatives hit / total |
| --- | ---: | ---: |
| A: threshold only | 44 / 48 | 51 / 96 |
| B: threshold plus guards | 44 / 48 | 0 / 96 |
| C: guards plus MiniLM L2 verifier | 43 / 48 | 0 / 96 |

TinyBERT L2 retained 25/48 paraphrases with zero hard-negative hits. Neither model
improved on B's zero observed false hits, so the default disables verification.
The optional verifier is a relevance model rather than an equivalence classifier;
its zero score cutoff is experimental and must not be interpreted as a probability.

The sole held-out evaluation used the frozen 0.82 selection (72 paraphrases,
144 hard negatives and 24 unrelated negatives):

| Test configuration | Paraphrase recall (95% Wilson) | Hard-negative false hits (95% Wilson) |
| --- | --- | --- |
| A: threshold only | 72/72, 100% [94.93%, 100%] | 91/144, 63.19% [55.07%, 70.63%] |
| B: threshold plus guards | 72/72, 100% [94.93%, 100%] | 3/144, 2.08% [0.71%, 5.95%] |
| C: guards plus MiniLM L2 verifier | 72/72, 100% [94.93%, 100%] | 0/144, 0% [0%, 2.60%] |

Configuration B missed the 1% target. C's test results do not change the dev-only
decision to leave verification disabled. No guards, lexicons or selected thresholds
were tuned after this evaluation. The package records both the dev selection and
the predeclared runtime fallback. Repackaging the same dataset, lexicon and weights
preserves the failed-qualification fallback even without the flag, preventing a
silent reset to the lower dev selection. To reproduce packaging without reading test data:

```sh
uv run --directory backend --frozen python scripts/package_calibration.py --conservative-fallback
```

The separate `python -m app.eval.finalize` entry point evaluates held-out test data
with the frozen dev selection. It validates dataset, lexicon, weights and library
identity; reserves an exclusive `.started` marker; and refuses to overwrite a report.
It does not expose threshold tuning arguments. Wilson intervals assume independent
pairs; template-related correlation means these intervals can be optimistic.

Commands below work in bash and PowerShell. Real-model commands require the
`semantic` extra and local readable weights. To run in the baked-model container:

```sh
docker compose run --rm --volume ./backend/eval:/app/eval api python -m app.eval.calibrate
# Final held-out report: run once, after freezing the selection.
docker compose run --rm --volume ./backend/eval:/app/eval api python -m app.eval.finalize
```

Manual verifier preparation and two-model calibration use
`scripts/download_verifiers.py` and `scripts/run_phase7_calibration.py`, with the
`/models` directory mounted persistently. Runtime never downloads weights, and
disabled verifier weights are not added to the normal API image. The manual
workflow reproduces dev embeddings and verifier scores; default CI remains ML-free.
`scripts/package_calibration.py` packages the dev selection under `app/services/data`.
Startup warns on configured embedding-model or lexicon-version mismatches.

Recommended first deployment: set the tenant to `semantic_shadow`. This performs
the semantic lookup and checks, then calls the provider for every request, including
exact repeats. It preserves normal billing and does not release reservations as a
cache hit. It records `shadow_outcome`, `cache_similarity`, `shadow_entry_id` and
`shadow_saved_cost`; the last field estimates hypothetical savings using the source
response's original cost. It is not actual savings and excludes local CPU cost.
Migration `0007` adds these fields and the new tenant mode. Its downgrade changes
shadow tenants to `off` before restoring the older mode constraint.

Bash:

```bash
curl -X PATCH "$BASE/admin/tenants/$TENANT_ID/cache" \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  --data '{"mode":"semantic_shadow"}'
curl "$BASE/admin/cache/calibration" -H "Authorization: Bearer $ADMIN_TOKEN"
curl "$BASE/admin/cache/stats" -H "Authorization: Bearer $ADMIN_TOKEN"
```

PowerShell:

```powershell
$adminHeaders = @{ Authorization = "Bearer $env:ADMIN_TOKEN" }
Invoke-RestMethod "$env:BASE/admin/tenants/$env:TENANT_ID/cache" -Method Patch `
  -Headers $adminHeaders -ContentType 'application/json' -Body '{"mode":"semantic_shadow"}'
Invoke-RestMethod "$env:BASE/admin/cache/calibration" -Headers $adminHeaders
Invoke-RestMethod "$env:BASE/admin/cache/stats" -Headers $adminHeaders
```

Outcomes are `would_hit`, `no_candidate`, or `would_reject:<reason>`; shedding and
verification failures remain misses and are visible in logs and statistics.
Stats include filtered persisted shadow outcomes, would-hit rate and projected cost,
per-check rejection counters, verifier outcomes, admission shed reasons and guard
open-time fraction. A tenant threshold below the calibrated floor requires
`"force":true`; the response's `Warning` header and structured
`tenant_cache_threshold_forced` event record the exception.

Deferred to later phases: freshness/invalidation APIs and generations, TTL changes,
time-sensitive prompt detection (7B), routing (8), evaluation/cascading (9), expanded
observability (10), dashboard (11), and broader benchmarking (12). PII scrubbing,
multilingual matching, multi-turn semantic matching and LLM-as-judge verification
are not included. The nearest candidate can be rejected even if another entry would
have passed; conservative false misses are preferable to unsafe reuse.

Async OpenAI-compatible text chat over OpenAI, Groq, Gemini, and a deterministic mock, with
PostgreSQL-backed tenants and API keys, explicit migrations, an admin API/CLI, and asynchronous
request accounting. Provider traffic uses httpx directly; the OpenAI SDK is a dev/example dependency.
Redis enforces rate limits and tracks monthly budget reservations. A dedicated executor provides bounded retries, deadlines, and
deployment balancing, passive health tracking and circuit breakers. Phase 6 adds opt-in tenant-scoped exact and semantic caching;
routing and Phase 7 safety/calibration/invalidation remain deferred.

## Phase 6 implementation notes

Caching defaults off. Admission precedes lookup, so RPM protects embedding work and a hard budget
block rejects before a cached response can be served. Cache hits retain original client-visible usage
but release TPM/budget reservations with zero tenant usage/cost. Writes are queued after delivery.
Canonical SHA-256 keys are versioned, tenant/scope/alias-specific and include all messages and
output-affecting generation parameters; transport flags and unknown parameters are excluded.
Semantic lookup is restricted to system-prefix plus one user message, with identical prior context
and generation settings. Multi-turn prompts use exact matching only: embeddings of a final message
alone cannot represent the full conversational meaning safely.

Requests require an explicit low temperature, text-only messages, and no tools, audio, logprobs or
multiple choices. `X-Gateway-Cache-Control` supports `no-cache`, `no-store`, and `bypass`; unknown
values warn and are ignored. Internal eligibility input is private and never serialized upstream.
Only nonempty, successful, complete `stop` responses within the entry-size bound may be stored.
The local pgvector image provides 0.8.7 (verified); iterative filtered HNSW search needs >=0.8.0.
See the Phase 6 qualification section for measured results and raw samples.

## Architecture

```mermaid
flowchart LR
    Client[Application / OpenAI SDK] --> API[FastAPI + body limit + request IDs]
    API --> Auth[Tenant-key authentication]
    Auth --> Gateway[Gateway service + accounting]
    YAML[Validated model registry] --> Gateway
    Gateway --> Admission[RPM / TPM / budget admission]
    Admission --> LedgerRedis[(Accounting Redis: no eviction)]
    Admission --> Cache[CacheService: policy and lookup]
    Cache --> CacheRedis[(Separate disposable cache Redis)]
    Cache --> Repo
    Cache --> CacheQueue[Bounded cache writer]
    CacheQueue --> Repo
    Cache -->|hit| Gateway
    Cache -->|miss or disabled| Selector[BalancedSelector: deployments then fallback models]
    Selector --> Executor[Executor: deadline + retry policy]
    Executor --> Providers[OpenAI / Groq / Gemini / Mock]
    Providers --> Pool[Shared async httpx pool]
    Gateway --> Queue[Bounded in-memory usage queue]
    Queue --> Writer[Background batch writer]
    Auth --> Repo[Repositories]
    Writer --> Repo
    Admin[Admin API / CLI] --> Repo
    Repo --> DB[(PostgreSQL + pgvector)]
```

SQLAlchemy async engine/session factory and the shared HTTP client are created in the app lifespan.
The writer drains before the DB engine is disposed. Sessions are never shared across concurrent
requests. Services orchestrate repositories; SQL statements live in the repository/database layers.

## Start from a clean clone

Prerequisites: Docker with Compose 2.24+, Python 3.11+, and uv. GNU Make is optional. No paid-provider
keys are needed. Configure `.env` from `.env.example` if desired; all defaults are development values.

```bash
docker compose up --build --detach --wait
docker compose exec -T api alembic upgrade head
seed=$(docker compose exec -T api python -m app.cli seed)
export GATEWAY_TENANT_KEY=$(printf '%s' "$seed" | python -c 'import json,sys; print(json.load(sys.stdin)["key"])')
uv sync --directory backend --frozen --python 3.12
uv run --directory backend python ../examples/openai_client_demo.py
```

PowerShell:

```powershell
docker compose up --build --detach --wait
docker compose exec -T api alembic upgrade head
$seed = docker compose exec -T api python -m app.cli seed | ConvertFrom-Json
$env:GATEWAY_TENANT_KEY = $seed.key
uv sync --directory backend --frozen --python 3.12
uv run --directory backend python ../examples/openai_client_demo.py
```

The API listens on `127.0.0.1:8000` with reload in Compose. PostgreSQL is bound only to
`127.0.0.1:55432`; Redis binds only to `127.0.0.1:56379`. Both use named volumes. `docker compose down`
stops the stack without deleting data. `seed` ensures a single `demo` tenant and creates a **new** key
on each run. It prints a one-time warning on stderr and JSON on stdout. Store the key securely;
there is no endpoint to recover it. Old seed keys remain valid until revoked or expired.

Migrations never run automatically, in dev or production. Run the explicit command above before
seeding or using the API. The initial migration installs `vector` and creates the tables/indexes;
Phase 6 adds vector-backed caching through migration `0005`. Migration privileges must permit extension
creation. The API image runs as a non-root OS user; database privileges are independently configured.

For local execution, start PostgreSQL, migrate with `uv run --directory backend alembic upgrade head`,
then run `uv run --directory backend uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --no-access-log`.
Those commands work in bash and PowerShell. Do not bind the local and Docker APIs to the same port.
Local settings read the repository-root `.env`; process environment takes precedence. Compose
injects its internal DB URL and mounted model path. Use its `POSTGRES_*` variables for connection
overrides; passwords with URL-reserved characters require a properly URL-encoded connection URL.

### Make targets and PowerShell equivalents

| Make | Direct command (also works in PowerShell) |
| --- | --- |
| `make up` | `docker compose up --build --detach --wait` |
| `make down` | `docker compose down` |
| `make migrate` | `docker compose exec -T api alembic upgrade head` |
| `make seed` | `docker compose exec -T api python -m app.cli seed` |
| `make test` | `uv run --directory backend --frozen pytest` |
| `make typecheck` | `uv run --directory backend --frozen mypy app tests scripts ../examples` |
| `make benchmark` | `docker compose --profile test run --rm --entrypoint /app/.venv/bin/python tests -m scripts.benchmark` |

`make lint` runs both commands below; `make format` uses the following formatting/fix commands.
All are PowerShell-compatible:

```sh
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
# Formatting:
uv run --directory backend --frozen ruff format . ../examples
uv run --directory backend --frozen ruff check --fix . ../examples
```

`make run-local` expands to the Uvicorn command above. `make test-docker` runs the two test-profile
commands in the verification section below. The runtime Docker stage excludes dev dependencies.

## Schema

```mermaid
erDiagram
    tenants ||--o{ api_keys : owns
    tenants ||--o{ request_logs : generates
    api_keys ||--o{ request_logs : authenticates
    request_logs ||--o{ request_attempts : records
    tenants {
        uuid id PK
        string name
        string slug UK
        string status
        text_array allowed_models "null = all enabled; empty = none"
        timestamptz created_at
        timestamptz updated_at
    }
    api_keys {
        uuid id PK
        uuid tenant_id FK
        string name
        string key_prefix UK
        string key_hash "HMAC only"
        string status
        timestamptz created_at
        timestamptz last_used_at
        timestamptz revoked_at
        timestamptz expires_at
    }
    request_attempts {
        uuid id PK
        uuid request_log_id FK
        int attempt_number
        text provider
        text upstream_model
        text deployment_id "nullable; Phase 4"
        string status
        text error_type
        int http_status
        numeric latency_ms
        numeric backoff_ms_before
        timestamptz created_at
    }
    request_logs {
        uuid id PK
        uuid tenant_id FK
        uuid api_key_id FK
        int attempts
        boolean fallback_used
        text requested_model
        text resolved_model
        text provider
        text upstream_model
        text deployment_id "nullable; Phase 4"
        string status
        text error_type
        int http_status
        bigint prompt_tokens
        bigint completion_tokens
        bigint total_tokens
        boolean usage_estimated
        numeric input_price_per_million
        numeric output_price_per_million
        numeric cost "18,8"
        numeric latency_ms
        numeric time_to_first_token_ms
        boolean stream
        text cache_status "hit_exact / hit_semantic / miss / bypass / skipped"
        timestamptz created_at
        jsonb request_body "opt-in only"
        jsonb response_body "opt-in only"
    }
```

Tenant/key/log statuses have DB check constraints. Foreign keys preserve attribution; there are no
delete endpoints. Key prefixes have a unique index. Request logs have indexes on
`(tenant_id, created_at)`, `(tenant_id, resolved_model, created_at)`, and `(api_key_id, created_at)`.
Unknown models leave resolved/provider/upstream fields null. Prices use `Numeric(24,12)`, costs
`Numeric(18,8)`, and timings `Numeric(18,3)`. All timestamps are timezone-aware; sessions use UTC.

For future monthly partitioning, migrate to `PARTITION BY RANGE(created_at)` with UTC monthly
boundaries and a composite `(id, created_at)` primary key (PostgreSQL requires the partition key in
partitioned uniqueness constraints). Backfill and validate existing rows before swapping tables;
create future partitions and retention maintenance explicitly. The request UUID remains
the request identity. Partitioning and retention jobs are **not** implemented in this phase.

## Retry and fallback execution

Gateway owns authorization, model resolution and accounting. `CandidateSelector.select(request,
primary)` supplies ordered candidates; `StaticFallbackSelector` expands registry edges depth first,
preserving declaration order and deduplicating targets. Phase 4 uses `BalancedSelector` and an asynchronous `HealthStateStore` interface.
The static selector remains available for legacy/custom execution policies. `Executor.execute` yields normalized responses/chunks and fills the supplied
per-request `ExecutionReport`: attempts, skipped candidates with reasons, final target, fallback flag,
and elapsed seconds. Clock, async sleep, uniform random source and timeout runner are injectable.

```mermaid
flowchart TD
    A[Resolve primary and check tenant permission] --> B[Select primary then static fallbacks]
    B --> C{Allowed, configured, enabled and context fits?}
    C -- No: note skip --> N{Next candidate?}
    C -- Yes --> D{Deadline budget and total attempt cap permit?}
    D -- No --> E[504 deadline or terminal upstream error]
    D -- Yes --> F[Call upstream / await first chunk]
    F -- Success --> G[Commit headers; deliver response or stream]
    F -- Bad request --> H[400 immediately]
    F -- Provider auth error --> N
    F -- Retryable error --> I{Retry budget and delay fit?}
    I -- Yes --> J[Full jitter backoff; respect Retry-After]
    J --> D
    I -- No --> N
    N -- Yes --> C
    N -- No --> K[503 with Retry-After when all routes are blocked]
    G -- Stream failure or timeout --> L[SSE error then DONE; no restart]
    G -- Success --> M[Log successful usage and all attempts]
```

Attempts include the initial call. Retry delays use full jitter from zero to
`min(RETRY_MAX_DELAY_MS, RETRY_BASE_DELAY_MS * 2^retry_index)`, starting at index zero.
For HTTP 429/503, numeric and HTTP-date Retry-After values are parsed; valid values impose a minimum
wait, capped by `RETRY_AFTER_MAX_SECONDS`. If the original upstream wait cannot fit the remaining
deadline plus the minimum useful attempt budget, execution skips retries on that target immediately.
A client disconnect cancels the upstream call or backoff before any new attempt starts.
Provider credential failures log the provider name at ERROR, never the key, and immediately try the
next allowed target. Malformed provider responses count as deployment failures and may use another
deployment; ordinary bad requests remain terminal.

The hard request deadline starts at HTTP ingress and covers body reads, authentication, all targets,
backoff, and stream lifetime. Authentication and body-read timeouts happen before accounting;
authenticated requests reaching the gateway always produce their best-effort log. Each upstream await is
bounded by the remaining budget. `REQUEST_MIN_ATTEMPT_SECONDS` reserves a configurable minimum useful
budget before starting an attempt; this is a conservative admission heuristic, not a prediction of
upstream latency. Deadline exhaustion returns `request_deadline_exceeded` (504). Exhausted upstream
timeouts/unavailability return 502 when a circuit has not blocked all routes. All-open or saturated
chains use the Phase 4 last-resort policy and then 503 with a sanitized, capped Retry-After. Messages never include raw upstream response bodies or credentials.

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `RETRY_MAX_ATTEMPTS_PER_TARGET` | 3 | Initial call plus retries, 1?100 |
| `RETRY_BASE_DELAY_MS` | 100 | Initial full-jitter ceiling in milliseconds |
| `RETRY_MAX_DELAY_MS` | 2000 | Exponential jitter ceiling in milliseconds |
| `RETRY_AFTER_MAX_SECONDS` | 30 | Maximum Retry-After wait/header value |
| `REQUEST_DEADLINE_SECONDS` | 60 | Total request deadline from HTTP ingress in seconds |
| `REQUEST_MAX_TOTAL_ATTEMPTS` | 8 | Global attempt cap across the chain |
| `REQUEST_MIN_ATTEMPT_SECONDS` | 0.01 | Minimum remaining budget to admit an attempt |
| `FIRST_CHUNK_TIMEOUT_SECONDS` | 10 | Maximum wait for first upstream chunk |
| `STREAM_IDLE_TIMEOUT_SECONDS` | 30 | Maximum wait between upstream chunks |
| `FALLBACK_MAX_CHAIN_LENGTH` | 4 | Maximum distinct targets including primary |

Model entries may declare ordered canonical aliases:

```yaml
# In a model entry:
fallbacks: [mock-echo]
```

The supplied `mock-primary` uses `upstream_model: echo:unavailable` and falls back to `mock-echo`,
working entirely locally. Change the SDK demo's `GATEWAY_MODEL` to `mock-primary` to exercise it:

```bash
export GATEWAY_MODEL=mock-primary
uv run --directory backend python ../examples/openai_client_demo.py
```

```powershell
$env:GATEWAY_MODEL = 'mock-primary'
uv run --directory backend python ../examples/openai_client_demo.py
```

Startup rejects missing/disabled references, self-reference, cycles, and oversized expanded chains.
A lower capability tier emits a warning. Permission checks apply to canonical aliases: disallowed
fallbacks are skipped silently and recorded in the execution report. Pre-flight context checks use
the existing byte estimator plus explicitly requested output tokens. Candidates too small are skipped;
recognized upstream context-length errors may try only a strictly larger context window. Estimation
is approximate and cannot guarantee provider acceptance. Other bad requests return immediately.
Disabled or unconfigured primaries are skipped without counting a provider attempt.

The response body `model` retains the requested alias, including for chunks, preserving Phase 1/2
client compatibility. `X-Gateway-Provider` and `X-Gateway-Model` identify the actual provider and upstream
model; `X-Gateway-Attempts` counts calls and `X-Gateway-Fallback-Used` is `true`/`false`.
`X-Gateway-Request-ID` correlates the log. Execution error responses include available metadata too.
Streams prime the upstream iterator before constructing the SSE response, so pre-first-chunk errors
can still return proper HTTP statuses or transparently retry/fall back. Even a role-only first chunk
commits the stream: from then on there is no retry or fallback. Failure, total-deadline expiry or an
idle timeout produces an SSE OpenAI-style error followed by `[DONE]`, with HTTP 200 and an error log.
First-chunk timeout is a retryable ProviderTimeout. Disconnects close the upstream iterator immediately.

Migration `0002` adds `request_logs.attempts` (historical rows default to 0), `fallback_used`, and
`request_attempts`. Existing `resolved_model`, `provider`, and `upstream_model` always describe the final
executed target; `requested_model` stays original. Attempts store sequence, provider/upstream model,
status, normalized error type, HTTP status (upstream if known, normalized otherwise), latency and preceding backoff. Their
UUID foreign key to `request_logs.id` prevents orphan trails; parent and trail commit atomically through
the existing best-effort bounded writer. Colliding IDs retain the first parent and trail. The admin
trail endpoint returns an ordered list (empty for unknown IDs or no recorded attempts). Usage aggregates
include fallback_rate (fraction of requests) and avg_attempts, including zero-attempt requests.

Successful attempts contribute actual tokens and Decimal cost to request logs. Failed calls with no
usage contribute zero. Phase 5 charges estimated usage for partially generated failed/cancelled streams;
attempts deliberately have no billing fields. Providers may charge for other failed attempts: those
unknown charges are **not** represented. Accounting is not an
upstream invoice. Skips are available in the execution report, not persisted as provider attempts.

Mock scripts may use `X-Mock-Failure` or a model suffix. Existing failures remain supported, plus
`rate_limit_then_success_2` (also unavailable/timeout), `retry_after_2`, `slow_first_1000` (ms), and
`stall_1_1000` (stall after one emitted chunk for 1000 ms). The header affects only the primary mock
attempts, never real adapters; a fallback can have its own script in its registered upstream model.
An unrecognized colon suffix in a registered mock upstream name remains an ordinary model name.

## Authentication and tenant isolation

Keys use `lgw_<8-character-prefix>_<43-character-random-secret>`. Python `secrets` generates both
components. Only HMAC-SHA256 hashes are stored, using `KEY_HASH_SECRET`; hashes are verified with
`hmac.compare_digest`. A prefix lookup returns a bounded cached snapshot for `AUTH_CACHE_TTL`
seconds (default 10; 0 disables caching). Raw keys are never cached or persisted. Digests are checked
on every request; expiry is checked against the current time even on cache hits. Losing or rotating
the hashing secret invalidates existing keys: create replacement keys through a controlled rotation.

Missing, malformed, unknown, revoked, expired, and wrong-secret keys share a generic 401 response.
A valid key for a suspended tenant receives 403. Admin operations require a separate Bearer
`ADMIN_TOKEN`, compared in constant time. Authentication DB failures return 503, not an authorization
bypass. Admin revocation, suspension, and allow-list edits evict affected snapshots immediately on the
serving instance. Redis pub/sub broadcasts invalidations to other instances; the configured TTL bounds staleness if a broadcast is lost.

`authenticate(request)` returns a frozen `AuthContext` containing tenant UUID, slug, key UUID,
model permissions, limits, and budget settings. `last_used_at` updates are queued rather than awaited on the request path.
An in-process throttle and a conditional DB update limit writes to roughly once per minute per key,
including across workers. These timestamps are best-effort, not audit guarantees.

`allowed_models=null` permits all enabled registry entries; `[]` permits none. Lists contain unique
gateway aliases, validated by the admin service. `/v1/models` filters by these permissions, including
only enabled entries. Requests using `provider/upstream_model` or a mock failure suffix resolve to the
same canonical alias before checking permissions. Denied models return 403; unknown models return 404. Disabled primaries are skipped in favor
of their configured allowed fallback chain. Models whose provider lacks a key remain discoverable; execution skips them and tries allowed
fallbacks, returning 503 with Retry-After when no target can serve the request.

## Completion API

```bash
curl http://localhost:8000/v1/models -H "Authorization: Bearer $GATEWAY_TENANT_KEY"
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_TENANT_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"mock-echo","messages":[{"role":"user","content":"Hello"}],"max_tokens":100}'
curl -N http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_TENANT_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"mock/echo","messages":[{"role":"user","content":"Hello"}],"stream":true}'
```

PowerShell:

```powershell
$headers = @{ Authorization = "Bearer $env:GATEWAY_TENANT_KEY" }
Invoke-RestMethod http://localhost:8000/v1/models -Headers $headers
$body = @{model='mock-echo'; messages=@(@{role='user';content='Hello'})} | ConvertTo-Json -Depth 5
Invoke-RestMethod http://localhost:8000/v1/chat/completions -Method Post -Headers $headers -ContentType application/json -Body $body
# The SDK demo exercises streaming without PowerShell curl quoting differences:
uv run --directory backend python ../examples/openai_client_demo.py
```

Supported fields remain `model`, text `messages`, `temperature`, `max_tokens`, `top_p`, `stop`, and
`stream`. Extra fields are accepted and ignored. No tools, multimodal messages, multiple choices,
or structured output modes are implemented. Successful SSE streams end with `data: [DONE]`.
Before the first chunk, failures retain their HTTP status; after headers, failures are SSE OpenAI
error events followed by `[DONE]` with HTTP 200. Clients must check for error events.

All errors use `{"error":{"message":"...","type":"...","param":null,"code":"..."}}`, including
validation (400), unknown resources (404), conflicts (409), and body limits (413). An exhausted gateway deadline
maps to 504; all-blocked deployments to 503 with Retry-After; other upstream failures to 502;
bad requests to 400; and malformed responses to 502 when no eligible fallback succeeds. Unexpected exceptions return generic 500 responses with no details.
Only retryable provider errors receive retries; auth misconfiguration can immediately fall back.

`X-Request-ID` compatibility is preserved: valid caller strings are echoed, otherwise generated.
The gateway assigns a new `X-Gateway-Request-ID` to each request,
reused as `request_logs.id`. Inserts use `ON CONFLICT (id) DO NOTHING`: duplicate IDs keep the
first record rather than failing a batch. Failed batches are
retried in independent per-record transactions so malformed records cannot discard healthy rows.
`/healthz` checks liveness. `/readyz` separately reports real DB connectivity and provider key
configuration; it does not validate migrations, upstream reachability, or provider credentials.
`MAX_BODY_BYTES` limits declared and chunked bodies before parsing or provider dispatch.

## Admin API and CLI

Admin list endpoints use `offset` (default 0) and `limit` (default 50, maximum 100), returning
`{data,total,offset,limit}`. Tenant/key responses use explicit schemas; listings and revocations
never include raw keys or hashes. Only key creation returns `key`, once.

| Method | Path | Purpose |
| --- | --- | --- |
| POST / GET | `/admin/tenants` | Create / list tenants |
| GET / PATCH | `/admin/tenants/{id}` | Inspect / change name, status, allowed_models |
| POST / GET | `/admin/tenants/{id}/keys` | Create / list keys |
| POST | `/admin/keys/{id}/revoke` | Revoke, idempotently |
| GET | `/admin/usage` | Paginated aggregates, including fallback_rate and avg_attempts |
| GET | `/admin/requests/{id}/attempts` | Ordered attempt trail (admin only) |

```bash
export ADMIN_TOKEN=dev-admin-token  # Development only
curl http://localhost:8000/admin/tenants -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' -d '{"name":"Team A","slug":"team-a","allowed_models":["mock-echo"]}'
# Replace UUIDs with values from creation/list responses:
curl http://localhost:8000/admin/tenants/TENANT_UUID/keys -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' -d '{"name":"backend","expires_at":"2030-01-01T00:00:00Z"}'
curl -X PATCH http://localhost:8000/admin/tenants/TENANT_UUID -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' -d '{"status":"suspended"}'
curl -X POST http://localhost:8000/admin/keys/KEY_UUID/revoke -H "Authorization: Bearer $ADMIN_TOKEN"
curl 'http://localhost:8000/admin/usage?group_by=model&provider=mock&limit=20' -H "Authorization: Bearer $ADMIN_TOKEN"
```

PowerShell:

```powershell
$adminHeaders = @{Authorization='Bearer dev-admin-token'} # Development only
$tenant = Invoke-RestMethod http://localhost:8000/admin/tenants -Method Post -Headers $adminHeaders -ContentType application/json -Body '{"name":"Team A","slug":"team-a","allowed_models":["mock-echo"]}'
$key = Invoke-RestMethod "http://localhost:8000/admin/tenants/$($tenant.id)/keys" -Method Post -Headers $adminHeaders -ContentType application/json -Body '{"name":"backend"}'
Invoke-RestMethod "http://localhost:8000/admin/tenants/$($tenant.id)" -Method Patch -Headers $adminHeaders -ContentType application/json -Body '{"status":"suspended"}'
Invoke-RestMethod "http://localhost:8000/admin/keys/$($key.id)/revoke" -Method Post -Headers $adminHeaders
Invoke-RestMethod 'http://localhost:8000/admin/usage?group_by=model&provider=mock&limit=20' -Headers $adminHeaders
```

`/admin/usage` supports `tenant_id`, canonical `model`, `provider`, `from` (inclusive), `to`
(exclusive), and `group_by=day|model|provider|tenant|deployment`. Dates require a timezone; day buckets use UTC.
Responses contain requests, success/error counts, prompt/completion/total tokens, total Decimal cost
(JSON string), average latency, and continuous p95 latency. Unknown-model failures form null model/
provider groups when unfiltered. Percentiles describe recorded request latency, including failures.

CLI commands work in bash and PowerShell (or through `docker compose exec -T api python -m app.cli`):

```sh
uv run --directory backend python -m app.cli create-tenant --name 'Team B' --slug team-b
uv run --directory backend python -m app.cli create-key --tenant-id TENANT_UUID --name backend
uv run --directory backend python -m app.cli seed
```

## Request accounting, costs, and privacy

Every authenticated completion reaching `Gateway.complete` or `Gateway.stream` submits exactly one
log record, including resolution failures, denied models, provider errors, unexpected errors, and
client disconnects. Auth failures, parsing failures, health, admin, and model-list requests do not
reach those service methods and are not request-log rows. For streaming errors, `http_status` is
the actual downstream status (200 after headers); `status=error` and `error_type` retain the failure.
Disconnects use `error_type=client_disconnected`, including before the first upstream chunk.

Registry prices are parsed directly as Decimal and snapshotted before dispatch. The pure cost
function computes `(prompt_tokens * input_price + completion_tokens * output_price) / 1_000_000`
and rounds half up to eight decimal places. Money never uses binary float arithmetic. Sample prices
are illustrative: verify them before using paid providers. DB rows retain snapshots even after a
registry change. This is accounting data, not a guarantee of provider billing equivalence.

Provider-reported usage is preferred. A stream without usage estimates completion tokens as
`ceil(UTF-8 output bytes / 4)`, and prompt tokens as the sum of per-message byte estimates plus four
tokens per message and two for framing. This deliberately cheap approximation varies by language,
provider, and model. Such rows set `usage_estimated=true`. Errors before any output with no reported
usage record zero tokens/cost as **unknown estimated usage**, not proof of no upstream charge.
Failed streams contribute zero tokens/cost, even if some output was delivered. TTFT measures
the first nonempty content delta; role-only chunks do not count. Total latency excludes queue flush.

`UsageLogger` submits with `put_nowait` to a bounded queue. A background worker batches records and
throttled key touches into transactions. Full queues drop records, increment `dropped_records`, and
emit a warning. DB write failures increment `failed_records`; they do not affect the completion.
Shutdown drains up to `USAGE_SHUTDOWN_TIMEOUT` then drops remaining work. The queue is in memory:
process crashes, shutdown deadlines, overload, and DB failures can lose logs. Durable delivery and
metrics are later work. No provider retries are hidden in this writer.

Bodies default to SQL NULL. Only `LOG_REQUEST_BODIES=true` stores parsed supported request fields
and normalized responses (stream chunks under `response_body.chunks`). No headers, tenant keys,
hashes, or provider secrets are attached. Body logging can retain confidential prompts, personal
data, and secrets users put in message text; it also increases memory/disk use and has no automatic
retention policy. Enable only with a suitable data policy. Structured JSON operational logs use a
safe field list and redact configured secrets; they never include bodies or raw exception messages.

## Configuration and production

Every variable and default is in `.env.example`: provider keys/URLs/timeouts, HTTP pool limits,
database URL/schema/pool/timeouts, auth TTL/capacity/throttling, body size, logging queue/batch/flush/
shutdown settings, and `LOG_REQUEST_BODIES`. `USAGE_LOGGING_ENABLED=false` is an explicit diagnostic
switch for the acceptance benchmark; it disables accounting, not authentication or last-used updates.

`APP_ENV=production` (and `test`) rejects missing, short (<32-character), or known development
`ADMIN_TOKEN` / `KEY_HASH_SECRET` values. Generate independent secrets, for example using
`python -c "import secrets; print(secrets.token_urlsafe(32))"` twice, then configure them through your
deployment environment. Validation hides input values in error messages. Production never runs
migrations automatically. The supplied Compose setup is for development with reload; use the image's
default command for production and explicitly configure DB credentials and deployment networking.

## Model registry and providers

`backend/models.yaml` is loaded and validated on startup. Missing/invalid files, duplicate aliases or
qualified IDs, bad metadata, and empty registries fail startup. Both aliases and registered
`provider/upstream_model` names work. Disabled models cannot be resolved. Restart after YAML edits.

```yaml
models:
  - name: mock-echo
    provider: mock            # openai | groq | gemini | mock
    upstream_model: echo
    input_price_per_1m: 0     # Decimal USD metadata
    output_price_per_1m: 0
    tier: small               # small | medium | powerful; unused for selection
    context_window: 8192
    enabled: true
```

```python
class LLMProvider(ABC):
    async def complete(self, request: ProviderRequest) -> NormalizedResponse: ...
    def stream(self, request: ProviderRequest) -> AsyncGenerator[NormalizedChunk, None]: ...
```

Real adapters use [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions),
[Groq compatibility](https://console.groq.com/docs/openai), and
[Gemini compatibility](https://ai.google.dev/gemini-api/docs/openai). They share HTTP/SSE transport;
Groq usage extensions normalize centrally, and Gemini maps developer messages to system messages.
Usage and finish reasons are validated. Missing full-response usage is a protocol error; missing
stream usage is estimated for accounting. Upstream responses are closed on cancellation, including
idle streams under ASGI 2.0/2.4. Each real provider is enabled only with a configured API key.

Add an adapter by implementing the interface, normalizing errors, adding typed settings and registry
provider support, and registering it only when configured. Add respx success/error/stream/cleanup
tests. Adapters need no knowledge of persistence or tenant policy. Change only `model` to select
`mock/echo`, `openai/gpt-4o-mini`, `groq/llama-3.3-70b-versatile`, or `gemini/gemini-2.5-flash`, subject
to permissions and account availability. For the SDK demo set `GATEWAY_MODEL`.

Mock replies are deterministic, with fake whitespace token counts and configurable latency. Use
`X-Mock-Failure` or a suffix like `mock/echo:timeout` for `timeout`, `rate_limit`, `unavailable`,
`bad_request`, `auth_error`, or `malformed_stream`. Failure headers do not affect real providers.

## Verification and benchmark

Integration tests use the **real Compose PostgreSQL server**, a separate `gateway_test` database,
and a fresh UUID-named schema per test, dropped afterward. Tests do not silently skip when the DB is
unavailable. Prepare once (bash and PowerShell):

```sh
docker compose up --detach --wait postgres
docker compose exec -T postgres createdb -U gateway gateway_test
uv run --directory backend --frozen pytest
```

If `gateway_test` already exists, omit `createdb`. `TEST_DATABASE_URL` overrides the local test URL.
The role needs permission to create schemas in this test database. No test uses the application DB.
Windows tests use a selector event loop for asyncpg. CI tests Python 3.11/3.12/3.13 against pgvector
PostgreSQL and separately builds/migrates/seeds the runtime stack and exercises the official SDK.

The Linux Docker test profile is also reproducible from either shell:

```sh
docker compose --profile test build tests
docker compose --profile test run --rm tests
docker compose --profile test run --rm --entrypoint /app/.venv/bin/python tests -m scripts.benchmark
```

Coverage measures the entire app at a 90% minimum, including greenlet/thread switches used by
SQLAlchemy. Tests cover auth, tenant isolation, admin CRUD/pagination/aggregates, Decimal costs,
estimated usage, body privacy, full queues, failed writers, shutdown, disconnects, and exactly-once
record submission for 200 requests with 20 concurrent. Real paid-provider smoke tests still require
your credentials. The benchmark performs five alternating pairs of 200 mock requests at concurrency
20, with warm auth, real PostgreSQL, real loopback HTTP through Uvicorn, and coverage disabled.
Operational request logs are suppressed equally in both modes to isolate accounting. It reports all
trials, median mean/p50/p95 latency, throughput, persisted row counts, and a paired 95% Student-t
interval for the mean-latency difference. Garbage is collected between trials; GC remains enabled
during timing. Five pairs give a noisy estimate, not an equivalence guarantee. This isolates accounting
overhead in a local HTTP deployment; it is not a paid-provider or internet-network performance claim. Results from this implementation
are recorded in `backend/benchmark-results.json` after verification.

Measured on this local Docker setup (five pairs, 200 requests per trial, 20 concurrent, zero mock
latency; values below are medians across trials):

| Measurement | Logging disabled | Logging enabled |
| --- | --- | --- |
| HTTP mean request latency | 61.364 ms | 58.422 ms |
| HTTP p50 | 55.292 ms | 50.359 ms |
| HTTP p95 | 115.079 ms | 115.644 ms |
| HTTP throughput | 300.360 req/s | 318.132 req/s |

The paired mean-latency difference was -0.950 ms, with a 95% t interval of [-9.429, 7.529] ms:
this HTTP sample does not distinguish an increase. All 1,005 enabled records (1,000 measured plus
five warm-ups) persisted; no records failed or dropped. A separate, more sensitive in-process ASGI
diagnostic measured 4.986 ms disabled versus 5.975 ms enabled, with a paired difference of +0.937 ms
and interval [0.034, 1.840] ms. Thus strict zero overhead is **not** established; accounting has a
detectable cost when network/server overhead is removed. Both sets of individual trials are retained
in the results file. Treat these as local acceptance measurements, not production capacity promises.

### Phase 3 acceptance measurements

The final Linux Docker run passes **313 tests**, with **99.944%** total coverage and **100%** executor
coverage. Clean Phase 2 at `a44065b` passes 232 tests with 99.928% coverage using the same dependencies.
Windows passed the 312-test full suite followed by all 38 executor tests after the final status edge
case was added. Ruff, formatting, and strict mypy pass; Linux equivalents also pass. Migration `0002`
was applied to the development stack and the official SDK demo completed normal and streaming
requests through `mock-primary`. CI retains its Python 3.11/3.12/3.13 matrix, adds the executor's 90%
coverage gate, and exercises the mock fallback chain in the Compose smoke test. Hosted CI has not
been submitted or observed from this workspace.

A measured 50 ms request deadline returned 504 in **64.372 ms** for normal requests and **55.186 ms**
for streaming (warm-auth Linux TestClient wall time; server times 53.61/52.22 ms). The deadline starts
at ingress, including body reads and authentication. Wall time includes test harness/scheduling and
cancellation cleanup. Deterministic unit tests separately verify exact budget boundaries without sleeps.

The original loopback HTTP benchmark was repeated on this Windows host using the unchanged
`scripts.benchmark`: five trials per mode, 200 requests per trial, concurrency 20, warm authentication,
zero mock latency, real PostgreSQL, coverage disabled. Values are medians across trial summaries:

| HTTP measurement | Phase 2, logging off | Phase 3, logging off | Phase 2, logging on | Phase 3, logging on |
| --- | --- | --- | --- | --- |
| Mean latency (ms) | 291.196 | 158.562 | 320.926 | 256.035 |
| p50 (ms) | 196.661 | 137.347 | 252.152 | 207.397 |
| p95 (ms) | 797.685 | 387.847 | 801.542 | 584.465 |
| Throughput (req/s) | 66.355 | 120.908 | 58.419 | 75.354 |

Each version persisted **1,005/1,005** enabled log rows, with zero drops/failures. The versions ran
sequentially, and the shared Windows host showed substantial drift. The apparent HTTP improvement
cannot be attributed to the executor and does **not** establish negative or zero overhead. These are
separate local measurements, not directly comparable to the historical Linux results above.

A supplementary diagnostic alternates the Phase 2 gateway source and current gateway in the same
process, sharing current mock/registry/schema code, with five pairs of 200 requests at concurrency 20.
It excludes HTTP, auth and persistence to focus on execution policy. Median mean latencies were
**0.615 ms** (Phase 2) and **1.573 ms** (Phase 3); median p50s were 0.344/0.897 ms and p95s
2.858/4.218 ms. The paired mean difference was **+0.566 ms**, with a 95% Student-t interval of
**[-0.573, 1.705] ms**. Five noisy pairs do not establish a precise overhead bound or zero cost.
This diagnostic is supplemental, not a substitute for the HTTP comparison.

Raw trials are in `backend/benchmark-phase2-local.json`, `backend/benchmark-phase3.json`, and
`backend/benchmark-executor-paired.json`. `backend/phase3-verification.json` records the acceptance
checklist, measured deadline values, validation scope and caveats. Reproduce the HTTP run with the
existing benchmark command above. The supplemental command works in bash and PowerShell (replace
the path with a detached checkout of `a44065b`):

```sh
uv run --directory backend --frozen python -m scripts.benchmark_executor --phase2-source /path/to/phase2/backend
```

## 12-phase roadmap

1. Foundation and unified gateway - complete.
2. Multi-tenancy, API keys, request logging and cost tracking - complete.
3. Retries, timeouts and fallback - complete.
4. Load balancing and circuit breaker - complete.
5. Rate limiting and budgets (including Phase 5.1 performance work) - complete.
6. Exact and semantic caching - implemented; qualification results below.
7. Cache safety and invalidation.
8. Model routing.
9. Evaluation and quality-checked cascading.
10. Observability.
11. Admin dashboard.
12. Benchmarking and hardening.

## Deferred to later phases

Cache safety/calibration/invalidation; model routing policy; evaluations/cascades; metrics/tracing and
Prometheus/Grafana; dashboard; broad benchmarking/production hardening; monthly log partitioning,
retention automation, and durable logging. Phase-specific benchmarks verify the implemented phases.

## Phase 4 deployment health design

Health is passive and in memory **per API process**. Workers and instances have independent
circuit states, in-flight limits, EWMA samples and admin overrides. A configured concurrency limit
is per worker, not a fleet-wide limit. Restarting clears this state. `HealthStateStore` is an
asynchronous protocol so a future shared implementation can replace it without executor changes.
Redis remains unused in Phase 4.

```mermaid
stateDiagram-v2
    [*] --> CLOSED
    CLOSED --> OPEN: failure threshold / 429 / authentication error / disable
    OPEN --> HALF_OPEN: cooldown expires and user request admitted
    OPEN --> HALF_OPEN: last-resort user probe
    HALF_OPEN --> OPEN: probe fails (increased cooldown)
    HALF_OPEN --> CLOSED: consecutive successful probes
    OPEN --> CLOSED: admin enable or reset
    CLOSED --> CLOSED: successful response or complete stream
```

Normal cooldown doubles after each trip, up to its configured maximum, and resets after sustained
successful traffic. Rate limits have a short separate cooldown honoring capped Retry-After;
authentication errors have a long separate cooldown. Request-caused 4xx errors and client
cancellations do not count as failures. Streams count as successful only on normal completion.
No background health requests are sent.

### Deployments and selection

```mermaid
flowchart TD
    A[Resolve model and tenant allow-list] --> B[Requested model deployments]
    B --> C[Exclude disabled, unavailable, open or saturated routes]
    C --> D[Order with the model balancing strategy]
    D --> E[Atomic slot and half-open probe admission]
    E --> F[Attempt under existing deadline and attempt caps]
    F -->|retryable failure| G[Different deployment of same model first]
    G -->|model attempts exhausted| H[Next allowed model in static fallback chain]
    F -->|complete response or normal stream end| I[Record outcome and release slot]
    F -->|error, timeout, cancellation or disconnect| I
    E -->|all blocked| J[One last-resort user probe: earliest cooldown]
    J -->|failure or admission unavailable| K[OpenAI-style 503 with Retry-After]
```

The selector retains excluded open/saturated routes as admission-only candidates; they receive no
ordinary traffic. The executor rechecks admission atomically before dispatch. This prevents a
selection/admission race from exceeding concurrency or half-open limits. Configured disabled routes,
missing credentials and manual disable are never bypassed. If capacity/probe slots are exhausted,
last-resort admission waits up to `HEALTH__LAST_RESORT_WAIT_SECONDS` (within the original request
deadline); a slot that remains unavailable produces 503. Last resort never exceeds a configured
concurrency/probe limit or the existing total attempt cap. It is counted/logged as `last_resort`
only when an attempt is admitted. Cooldown bypass is deliberate: a request can recover service
before a conservative passive cooldown expires, at the cost of one protected user probe per request.

Retry-After is the earliest remaining eligible circuit cooldown, rounded up to whole seconds with
a minimum of one; the HTTP header retains the existing `RETRY_AFTER_MAX_SECONDS` cap. It is a
retry hint, not a reservation. With no credentials or no enabled routes, there is no safe candidate
to probe and the response is 503 without an upstream call. Once a stream is committed it is never
restarted, including when it was the last-resort probe. Client-visible stream errors remain SSE
errors followed by `[DONE]`. Phase 4 intentionally changes all-open terminal statuses from the
Phase 3 502/429 policy to 503; a 429 cooldown also moves immediately to another route/model.

```yaml
models:
  - name: llama-pool
    input_price_per_1m: 0.59
    output_price_per_1m: 0.79
    tier: medium
    context_window: 131072
    enabled: true
    balancing: least_inflight
    # fallbacks: [another-registered-model]
    deployments:
      - id: groq-east
        provider: groq
        upstream_model: llama-3.3-70b-versatile
        api_key_env: GROQ_EAST_API_KEY
        base_url: https://api.groq.com/openai/v1
        weight: 3
        enabled: true
        max_concurrency: 20
        label: east
      - id: groq-west
        provider: groq
        upstream_model: llama-3.3-70b-versatile
        api_key_env: GROQ_WEST_API_KEY
        weight: 1
        input_price_per_million: 0.60
        output_price_per_million: 0.80
```

Deployment IDs must be globally unique, including implicit legacy IDs (the gateway model alias).
Explicit real-provider deployments require a valid environment variable name. Missing or blank keys
warn and mark that deployment unavailable; no key value enters the registry or admin response.
Supply custom key variables in the process/container environment. The legacy provider settings still
read `.env`. Adapters have separate credentials, headers and URLs and share the app's HTTP pool.
Prices default to the model's Decimal prices; overrides use the `*_price_per_million` names above.
Migration `0003` adds nullable `deployment_id` to attempts and final request logs, and can be downgraded.
Historical rows retain null. `X-Gateway-Deployment` identifies the serving route; all Phase 3 response
headers and the requested alias in the response body remain supported.

| Strategy | Behavior |
| --- | --- |
| `weighted_round_robin` | Smooth deterministic weighted schedule, stable declaration-order tie breaks |
| `weighted_random` | Weighted sampling without replacement for each request's candidate order |
| `least_inflight` (default) | Random two-choice comparison of in-flight/weight; randomized ties |
| `latency_ewma` | Prefer lower successful total latency, or content TTFT for streams; cold routes sampled first; random exploration |

Weights target selection shares for the two weighted strategies. P2C balances concurrent work and
EWMA favors measured latency; neither promises weighted request shares. Their distributions depend
on overlap, latency and exploration. A single implicit deployment retains the original provider,
upstream name and price resolution, with Phase 4 health admission applied. Candidate eligibility
still enforces canonical tenant permissions and the Phase 3 approximate context pre-flight.

The supplied `mock-balanced` example includes two healthy routes weighted 3:2, a slow route and a
seeded flaky route, plus a fallback to `mock-echo`. It needs no upstream keys. To exercise it:

```bash
export GATEWAY_MODEL=mock-balanced
uv run --directory backend python ../examples/openai_client_demo.py
curl http://localhost:8000/admin/deployments -H "Authorization: Bearer $ADMIN_TOKEN"
curl -X POST http://localhost:8000/admin/deployments/mock-east/disable -H "Authorization: Bearer $ADMIN_TOKEN"
```

```powershell
$env:GATEWAY_MODEL = 'mock-balanced'
uv run --directory backend python ../examples/openai_client_demo.py
$adminHeaders = @{ Authorization = "Bearer $env:ADMIN_TOKEN" }
Invoke-RestMethod http://localhost:8000/admin/deployments -Headers $adminHeaders
Invoke-RestMethod -Method Post http://localhost:8000/admin/deployments/mock-east/disable -Headers $adminHeaders
```

Replace `disable` with `enable` or `reset-circuit` to force-close/reset the circuit. Overrides are
runtime only, affect the serving process only, and disappear on restart. Enabling cannot override a
YAML-disabled model/deployment or create missing credentials. Admin state includes per-state transition
counters, last-resort/attempt/error/byte/chunk counters, bounded recent outcomes, EWMA, in-flight/probe
counts and time remaining. `last_state_change` is local monotonic-clock seconds, not a wall timestamp.
`GET /admin/usage?group_by=deployment` groups persisted usage by the final deployment, including a
null group for historical/undispatched requests. Existing ADMIN_TOKEN authentication protects all routes.

### Phase 4 configuration reference

Settings use nested environment names (`HEALTH__...`) and validate on startup. All durations below
are seconds. Defaults require no additional environment variables.

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `MOCK_ENABLED` | true | Enable mock adapters and their YAML scripts |
| `HEALTH__ENABLED` | true | Circuit admission/tripping switch; false is intended for benchmark comparison; slot tracking remains active |
| `HEALTH__CONSECUTIVE_FAILURES` | 3 | Hard failures to trip |
| `HEALTH__WINDOW_SIZE` | 100 | Maximum eligible outcomes in the count-based sliding window |
| `HEALTH__MINIMUM_REQUESTS` | 10 | Minimum outcomes before checking window failure rate |
| `HEALTH__FAILURE_RATE` | 0.5 | Window failure fraction that trips |
| `HEALTH__COOLDOWN_SECONDS` | 10 | Initial hard-failure cooldown |
| `HEALTH__MAX_COOLDOWN_SECONDS` | 300 | Maximum exponential hard-failure cooldown |
| `HEALTH__HEALTHY_RESET_SECONDS` | 60 | Sustained healthy period before resetting trip backoff |
| `HEALTH__PROBE_CONCURRENCY` | 1 | Strict maximum concurrent half-open/forced probes |
| `HEALTH__PROBE_SUCCESSES` | 2 | Consecutive successful probes required to close |
| `HEALTH__RATE_LIMIT_SECONDS` | 1 | 429 cooldown when Retry-After is absent |
| `HEALTH__RATE_LIMIT_MAX_SECONDS` | 30 | Maximum 429 cooldown including Retry-After |
| `HEALTH__AUTH_COOLDOWN_SECONDS` | 300 | Separate authentication-error cooldown |
| `HEALTH__LAST_RESORT_WAIT_SECONDS` | 0.1 | Maximum admission wait when capacity/probe slots are occupied |
| `HEALTH__EWMA_ALPHA` | 0.2 | New sample contribution to latency EWMA |
| `HEALTH__EXPLORATION_PROBABILITY` | 0.05 | EWMA random exploration probability |

Every deployment setting is shown in the YAML example; `id`, `provider`, `upstream_model` are required,
`api_key_env` is required for real providers, `weight` defaults to 1, `enabled` to true, and
`base_url`, `max_concurrency`, `label`, and both price overrides are optional. Model `balancing`
defaults to `least_inflight`; the `deployments` block is optional for legacy models. An enabled model
must declare at least one enabled deployment, even if credentials are currently unavailable.

Mock-only optional `mock` settings: `latency_ms=0` plus uniform `[0, random_latency_ms=0]` delay;
`failure_probability=0` with private `seed=0` RNG; `healthy_requests=null` followed by one
`unavailable_seconds=0` incident then recovery; `retry_after=null` for persistent rate limiting with
that Retry-After value. These settings are inactive when `MOCK_ENABLED=false`. Existing suffix/header
failure scripts remain supported. Clock, sleep and RNG injection make unit tests independent of real
sleeping. Production benchmarks deliberately use real time and loopback HTTP.

Reproduce all Phase 4 benchmarks in one session (same command in bash and PowerShell):

```sh
git worktree add --detach ../llm-gateway-phase3 ac3a502
uv run --directory backend --frozen python -m scripts.benchmark_phase4 --phase3-source ../../llm-gateway-phase3/backend
```

This alternates five Phase 3/4 pairs of 200 requests at concurrency 20, then measures 2,000 requests
per strategy and the same fixed passive incident with the breaker enabled/disabled in five alternating pairs. It uses the
same interpreter, worker command, loopback HTTP, payload, real test PostgreSQL and warm authentication
for both revisions. Raw per-request measurements, transition events, summaries and a paired 95% t
interval are saved in `backend/benchmark-phase4.json`. No coverage or simultaneous test workload
should run during measurement. The incident uses target offered load (80 req/s; actual timing is retained), a two-second failure
window, 5 ms healthy responses and 40 ms failed attempts, so retry latency is measurable.

### Phase 4 measured acceptance results

The local Linux Docker suite passes **349 tests** with **99.9562%** total coverage, above the
Phase 3 99.944% result. Health, balancing, executor and deployment provider construction have
**100% coverage**. Ruff, formatting and strict mypy pass. Migration `0003` passed an isolated
upgrade/downgrade/upgrade check. [Hosted implementation CI](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/47855066014)
passed Python 3.11/3.12/3.13 plus the Compose migration and official SDK smoke test. The branch's
latest hosted status is also reported with the delivered change.

One complete Windows session compared Phase 3 `ac3a502` and the Phase 4 gateway source at `f8e80cb`.
Both revisions used the same interpreter/dependencies, worker, warm auth, logging, PostgreSQL,
loopback HTTP and high-resolution selector loop. The loop uses perf_counter time/resolution:
default Windows asyncio may wake sub-15.6-ms timers early under active I/O, which invalidated an
earlier incident run. Final figures below exclude interrupted runs, retained separately as
`benchmark-phase4-interrupted*.json`. These local measurements do not predict production capacity;
the measurement loop is explicit and may differ from a production server's default event loop.

Happy path: five alternating pairs, 200 requests per trial, concurrency 20, no failures and zero
mock latency. Table entries are medians of the five trial summaries.

| Measurement | Phase 3 | Phase 4 |
| --- | ---: | ---: |
| Mean latency (ms) | 65.616 | 63.830 |
| p50 (ms) | 51.446 | 47.733 |
| p95 (ms) | 145.926 | 142.360 |
| Throughput (req/s) | 292.969 | 300.618 |

The paired mean-latency difference was **-1.234 ms**, with a 95% Student-t interval of
**[-5.700, 3.232] ms**. It is **not statistically distinguishable from zero**. This is not evidence
of negative overhead or equivalence; five pairs are a small, noisy local sample.

Distribution: 2,000 requests per strategy over three deployments weighted 3:2:1; zero mock latency.

| Strategy | Deployment 0 | Deployment 1 | Deployment 2 | Weighted nominal shares |
| --- | ---: | ---: | ---: | --- |
| `weighted_round_robin` | 50.00% | 33.35% | 16.65% | 50.00 / 33.33 / 16.67% |
| `weighted_random` | 47.30% | 35.60% | 17.10% | 50.00 / 33.33 / 16.67% |
| `least_inflight` | 33.75% | 32.95% | 33.30% | 50.00 / 33.33 / 16.67% |
| `latency_ewma` | 52.30% | 10.40% | 37.30% | 50.00 / 33.33 / 16.67% |

The weighted strategies fall within three binomial standard errors per share at N=2,000. Random
sampling deviated by up to **2.7 percentage points**, which is visible rather than rounded away.
The deterministic 12,000-draw unit test separately passes a two-percentage-point tolerance. P2C and
EWMA do not target weighted request shares: zero-latency mocks leave little concurrent work for
P2C to balance, while EWMA follows quantized local timing and exploration. Their shares should not
be read as a weighted-random correctness test.

Failover/recovery: five alternating enabled/disabled pairs, two deployments, target offered load
80 req/s (actual starts retained; Windows scheduling lowers achieved rate), failure window t=1..3 s,
healthy latency 5 ms and failing attempts 40 ms. Medians across five trials per mode:

| Measurement | Breaker enabled | Breaker disabled |
| --- | ---: | ---: |
| Client error rate during incident | 0.00% | 0.00% |
| First failed attempt to OPEN (ms) | 74.677 | N/A |
| Extra p95 versus pre-incident latency (ms) | 7.418 | 46.491 |
| Recovery to first returned traffic (ms) | 69.657 | 29.422 |
| Failed upstream attempts per trial | 6 | 57 |

Both modes served requests through retries, so no client-error-rate advantage is claimed. The
measured benefit is fewer failed upstream attempts and lower extra p95; cooldown slightly delays
rediscovery. Every enabled trial recovered to CLOSED with zero in-flight/probe slots. All
**14,024/14,024** expected benchmark log rows persisted, with zero drops, write failures or client
errors. These are descriptive incident measurements, not a confidence-bound guarantee for production.

Raw per-request data, trial summaries and transition events: `backend/benchmark-phase4.json`.
Compact benchmark summary: `backend/phase4-benchmark-summary.json`. Acceptance checklist and
caveats: `backend/phase4-verification.json`. Full local test output: `backend/phase4-test-output.txt`.
`benchmark-phase4.failure.json` is the preserved failure diagnostic from an earlier interrupted
session, not the outcome of the complete final session.

| Acceptance criterion | Result |
| --- | --- |
| 1. Weighted distribution and legacy configuration | PASS with documented Phase 4 health-status changes |
| 2. Isolation and recovery | PASS |
| 3. Client, rate-limit and auth outcomes | PASS |
| 4. All-down behavior | PASS; last-resort admission preserves concurrency/deadline limits |
| 5. In-flight correctness | PASS |
| 6. Retry and fallback | PASS |
| 7. Admin and secrecy | PASS |
| 8. Benchmarks | PASS; complete-session raw JSON retained |
| 9. Prior behaviors and local/hosted checks | PASS |
| 10. Documentation and scope | PASS |


## Phase 5: rate limits and budgets

```mermaid
flowchart LR
    A[Authenticate] --> R[Atomic key + tenant RPM / TPM reservation]
    R --> B[Monthly tenant budget reservation]
    B --> E[Execute retries / fallbacks once per client request]
    E --> C[Reconcile actual tokens and cost]
    C --> L[Best-effort request log]
```

Token buckets refill continuously using Redis TIME. Capacity is the effective limit times
`RATE_BURST_MULTIPLIER` (default 1). Admission checks all four buckets before writing any;
rejection consumes nothing. Each key inherits its nullable setting from the tenant, then the global
default. The tenant aggregate independently uses tenant override then global default. Zero explicitly
means unlimited; null means inherit. TPM reserves the prompt byte estimate plus requested max_tokens
or the configured default, capped to the primary context window. Reconciliation refunds unused tokens
or creates debt for an underestimate, capped above at capacity. Retries consume no extra allowance. Redis admission is bounded by the remaining ingress deadline
and reduces the time left for execution; expiration before admission completes returns 504 without
starting a provider attempt.
The six X-RateLimit headers report the scope with least remaining allowance (zero denotes unlimited).
Reset is seconds until full refill. Absolute RPM and TPM burst capacities may be set independently. Retry-After is integer seconds until admission could succeed;
a reservation larger than burst capacity requires reducing max_tokens or increasing the limit.

Monthly budgets are USD, matching model prices and request_logs.cost. Python Decimal converts costs
to integer units of 0.00000001 USD; Redis uses HINCRBY and Lua compares integer strings, never
INCRBYFLOAT or floating point currency. Admission reserves prompt and output costs using the highest
prices across the permitted fallback chain and enabled deployments. Success reconciles the final
successful attempt; failure refunds, while partial failed/cancelled streams charge byte-estimated
usage and mark usage_estimated. Provider charges for unsuccessful attempts remain unknown.

Budget state progresses through ok, warning (configured percentages), exceeded (100%). Soft mode
continues serving in all states. Hard mode rejects new admission at 100% with insufficient_quota;
hard-blocked is an enforcement condition over exceeded, recorded as hard_block_started. In-flight
requests finish normally. Estimates can cross the budget, so overshoot is bounded by outstanding
reservations **only when actual costs do not exceed estimates**; estimator inaccuracies or upstream
charges unknown to the gateway invalidate a strict monetary bound. The optional budget header emits
warning/exceeded only. Threshold events are recorded once per tenant/month/kind/threshold, including
null thresholds, using a Redis outbox and PostgreSQL NULLS NOT DISTINCT uniqueness. Outbox delivery is acknowledged
only after the database commits; a concurrent new event invalidates the acknowledgment. Bounded
SCAN pages discover pending events and expirations even after budget removal or month rollover,
while acknowledged outboxes avoid repeated database writes.

Reservations expire after RESERVATION_TTL_SECONDS and are released by the reaper or the next budget
operation. Maximum stuck reservation time while Redis and the worker are healthy is TTL plus reaper interval
plus one sweep's processing time (up to another sweep per 1,000 expired reservations). Late completions still charge actual
spend. A crashed request whose upstream billed tokens but never logged usage cannot be reconstructed.
The completed-request idempotency ledger expires with its period after 62 days of inactivity.
Budget periods use the HTTP ingress timestamp, matching request_logs.created_at even when admission
crosses UTC midnight. Month rollover selects a new UTC period key; no reset scheduler is required.

```mermaid
stateDiagram-v2
    [*] --> ok: new UTC ingress month
    ok --> warning: warning threshold reached
    ok --> exceeded: 100 percent reached
    warning --> exceeded: 100 percent reached
    state "hard blocked (exceeded + hard policy)" as hard_blocked
    exceeded --> hard_blocked: next admission with hard enforcement
    hard_blocked --> exceeded: enforcement changed to soft
    warning --> ok: reservation refund below thresholds
    exceeded --> warning: reservation refund below 100 percent
    hard_blocked --> ok: new month or sufficient budget increase/refund
```

Thresholds include reservations. Reconciliation can return any state to ok when usage falls below
all thresholds; a new month uses independent keys. The hard-blocked node is the enforcement condition,
while the stored/header state remains exceeded.

### Redis key schema

All keys start with configurable REDIS_PREFIX, default lgw. `{tenant-uuid}` is a Redis Cluster hash tag;
all keys in each script share that slot. The current pool targets a standalone Redis deployment;
hash tags prepare the scripts for a future cluster client.

| Key suffix after `<prefix>:{tenant-uuid}` | Type / TTL |
| --- | --- |
| `:rpm`, `:tpm` | tenant token bucket hashes; max(reservation TTL, deadline+60, burst multiplier*120) seconds |
| `:key:<key-uuid>:rpm`, `:key:<key-uuid>:tpm` | key token bucket hashes; same TTL (extended to preserve any token debt until refill) |
| `:rate-reservation:<request-uuid>` | reserved tokens string; same TTL, deleted on reconcile |
| `:budget:YYYY-MM:counter` | exact spend/reserved integer strings and state; 62 days |
| `:budget:YYYY-MM:reservations`, `:expiry` | request cost hash and expiry sorted set; 62 days |
| `:budget:YYYY-MM:done`, `:events`, `:delivered` | idempotency hash, durable event outbox and delivery acknowledgment; 62 days |
| `:budget:YYYY-MM:counter:lock` | rebuild owner token; 30 seconds |

`<prefix>:auth-invalidation` is a pub/sub channel (no stored key). Scripts load on startup, execute
with EVALSHA, and fall back to EVAL after SCRIPT FLUSH. Redis AOF uses appendfsync everysec and the
redis_data named volume. On counter loss, a lock holder rebuilds SUM(cost) from current UTC month
request_logs and retains live reservations. Logs are best-effort and rebuilt totals may undercount.
Hourly reconciliation records drift; above tolerance it records reconciled_adjustment and raises
Redis to a larger DB sum. It preserves larger Redis spend because lost log rows are not refunds.
Repeated adjustments are counted/logged; the schema records at most one adjustment event per period.

### Configuration

Durations are seconds; environment variables use the uppercase setting name.

| Setting | Default | Meaning |
| --- | --- | --- |
| REDIS_URL | redis://127.0.0.1:56379/0 | Redis URL (Compose uses redis:6379) |
| REDIS_PREFIX | lgw | Namespace; braces prohibited |
| REDIS_POOL_SIZE | 100 | Maximum connections including pub/sub |
| REDIS_COMMAND_TIMEOUT | 0.025 | Whole command deadline, including script fallback |
| REDIS_CONNECT_TIMEOUT | 0.025 | Socket connect timeout |
| REDIS_FAIL_OPEN | true | Serve through Redis outage |
| REDIS_ERROR_THRESHOLD | 3 | Consecutive failures before local guard opens |
| REDIS_COOLDOWN_SECONDS | 1 | Skip period, then automatic probe; log rate limit |
| DEFAULT_RPM / DEFAULT_TPM | 0 / 0 | Global defaults, zero unlimited |
| RATE_BURST_MULTIPLIER | 1 | Bucket capacity divided by effective limit |
| DEFAULT_RPM_BURST / DEFAULT_TPM_BURST | unset | Optional independent absolute burst capacities, override multiplier |
| RESERVATION_DEFAULT_MAX_TOKENS | 1024 | Output reservation when max_tokens absent |
| RESERVATION_TTL_SECONDS | 120 | Budget reservation lifetime; set above request deadline |
| RESERVATION_REAPER_INTERVAL | 10 | Reap expirations and persist outbox interval |
| BUDGET_RECONCILE_INTERVAL | 3600 | Compare counters with DB |
| BUDGET_DRIFT_TOLERANCE | 100 | Integer currency units before adjustment event |
| BUDGET_HEADER_ENABLED | true | Emit X-Gateway-Budget-State when non-ok |
| REJECTED_LOG_PER_KEY_MINUTE | 10 | Individual rejection logs per key per process per UTC minute |

Rejection sampling bounds the writer queue under repeated-key attacks. Additional rejections increment
`rejection_logs_suppressed`; total `rate_limited` and skipped-accounting counts are local service counters.
The sampler's bounded map can evict entries under many-key attacks. /admin/usage rate_limited_count
counts persisted sampled rows, not all rejected traffic. Structured Redis errors are logged at most
once per cooldown; health-guard skips are counted without additional network calls.

| Failure | Default fail-open | Fail-closed |
| --- | --- | --- |
| Redis down/slow at startup | starts, readyz degraded, HTTP 200 | starts, readyz not_ready, HTTP 503 |
| Redis down/slow during admission | serve; skip limits/accounting and count | clear redis_unavailable 503 |
| Redis down during final reconciliation | serve; count failed reconcile, reservation expires | served response retained; count failed reconcile |
| Recovery | probe after cooldown, enforce automatically | each admission retries Redis |

Admin requires ADMIN_TOKEN. GET/PUT `/admin/tenants/{id}/rate-limits` and
`/admin/keys/{id}/rate-limits` accept rpm_limit/tpm_limit (nullable integers).
GET/PUT `/admin/tenants/{id}/budget` accepts monthly_budget (decimal string or null),
enforcement (soft/hard), and warn_thresholds (integers 1..100, sorted and deduplicated).
GET `/admin/budgets?state=warning&offset=0&limit=50` filters then paginates configured tenants.
GET `/admin/budget-events` accepts tenant_id, kind, period (UTC timestamp), offset, limit.
POST `/admin/tenants/{id}/budget/reconcile` returns Redis/DB/drift integer units. Missing entities
return 404; invalid limit/budget payloads return 422. Budget GET explicitly reports accounting_available
false during fail-open outages, so its zero placeholder spend must not be interpreted as authoritative.

### Deferred to later phases

Cache safety (7), routing (8), evaluation/cascading (9), observability (10), dashboard (11),
and benchmarking features (12) are deferred. Phase 5 validation benchmarks are included only as
verification. Circuit breaker state remains per-process. Auth invalidation is best-effort pub/sub
with TTL fallback. Usage persistence, token estimates, crash accounting, and Redis AOF durability
are approximate; budgets are operational controls, not invoices or a billing ledger.


### Phase 5 verification commands

The Lua, concurrency, rebuild, and pub/sub tests require real Redis from Docker Compose; no fake
Redis implementation is used. Run on the same stack as PostgreSQL. These commands work in bash
and PowerShell (create gateway_test only once on a fresh volume):

```sh
docker compose up --detach --wait postgres redis
docker compose exec -T postgres createdb -U gateway gateway_test
uv sync --directory backend --frozen --python 3.12
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests scripts ../examples
uv run --directory backend --frozen pytest
# Linux verification on Windows, including the same real Redis tests:
docker compose --profile test run --build --rm tests
```

Reproduce Phase 5 measurements with no simultaneous local tests or other benchmarks:

```sh
git worktree add --detach ../llm-gateway-phase4 1d6a473
uv run --directory backend --frozen python -m scripts.benchmark_phase5 --phase4-source ../../llm-gateway-phase4/backend
```

Both shells use the same commands. There was no Phase 4 tag, so 1d6a473 is the committed Phase 4
baseline. The runner alternates five pairs of 200 requests at concurrency 20, with identical models,
prices, warm authentication, logging, database, interpreter, measurement loop and HTTP workers.
Phase 5 enables generous RPM/TPM limits and a USD 100000 budget. It then tests 500-request bursts
over two real API processes sharing Redis, continuously offers 20 req/s while killing/restarting the
Compose Redis service, and checks a known-cost workload with failures and cancelled streams.
**The outage experiment deliberately stops the development Compose Redis service.** Use an isolated
stack; do not run against shared infrastructure. Raw request-level results are saved in
backend/benchmark-phase5.json. Temporary benchmark settings containing credentials are removed
with their temporary directory; raw results contain no keys.


### Phase 5 measurements and review notes

The final Windows/Docker Desktop session measures gateway commit 0c7f2c5. It uses an explicit
**250 ms Redis command/connect timeout**, 40 warmup requests per worker, pool size 100, and a
0.1-second maintenance interval for both revisions (Phase 4 ignores Redis-only settings). This differs
from production defaults of 25 ms and a 10-second maintenance interval. The first default-25-ms session
activated fail-open during local connection/load spikes: 494 of 500 accuracy responses skipped rate
enforcement. Its incomplete raw data remains in `backend/benchmark-phase5-default25ms-incomplete.json`
and is **not** an accuracy or overhead result. Calibrate deadlines to event-loop/Redis latency:
shorter fail-open deadlines trade enforcement availability for serving availability. Earlier complete
measurements remain in Git history; these tables use the final-source session throughout.

Five alternating pairs, 200 requests per trial, concurrency 20. The table pools the 1,000 measured
requests per revision; throughput is total requests divided by total measured time:

| Measurement | Phase 4 | Phase 5 |
| --- | ---: | ---: |
| Mean latency (ms) | 60.707 | 289.695 |
| p50 latency (ms) | 42.962 | 268.541 |
| p95 latency (ms) | 160.802 | 544.186 |
| Throughput (req/s) | 309.160 | 67.434 |

The paired mean-latency increase is **228.988 ms**, with a 95% Student-t interval of
**[159.508, 298.467] ms**. It is statistically distinguishable from zero in this session. This is
substantial measured overhead; no low-overhead or production-readiness latency claim is made. Five
local pairs are a small sample, and these Windows/Docker results do not predict production capacity.
Each measured Phase 5 happy-path response was checked for active rate enforcement rather than
silently including fail-open traffic.

| Two-process burst, same key / tenant, 500 requests | Observed | Allowed |
| --- | ---: | ---: |
| 100 RPM, burst 100, 6.314 seconds | 110 admissions | 110 including refill |
| 200 TPM, burst 200, 6.018 seconds | 106 admissions / 212 actual tokens | 220 tokens including refill |

Neither accuracy experiment had 5xx errors or skipped rate enforcement in its response headers.
The deterministic fixed-clock Redis test admits exactly 100 of 500 contenders, so refill is not
confused with excess instantaneous burst capacity.

Outage: continuous offered load 20 req/s; actual starts averaged roughly 16-17 req/s. Redis was killed,
held for three seconds, and restarted. Kill command through confirmed availability took
**6.448 seconds**, including Docker restart time.
There were **0/251 client errors** overall,
including **0/105** during the outage. p95 was **149.892 ms** before
and **266.252 ms** during the outage, a rise of
**116.36 ms**. Limits resumed **0.640 seconds**
after Redis became reachable. Serving availability passed; negligible added tail latency was **not**
established. This uses the explicit 250 ms timeout, not the 25 ms production default.
Forced reconciliation returned Redis spend 777300 versus database
805500 integer units: **-28200 units ($-0.000282)**
of drift. Reconciliation records the adjustment and raises an undercounted Redis value.

| Known-cost workload: 20 successes, 5 failures, 5 cancelled streams | USD | Drift from expected |
| --- | ---: | ---: |
| Expected from mock prices and defined partial-stream estimator | 0.00011500 | 0 |
| Redis committed spend | 0.00011500 | 0 |
| request_logs SUM(cost) | 0.00011500 | 0 |

Raw request-level data: `backend/benchmark-phase5.json`. Compact tables:
`backend/phase5-benchmark-summary.json`. Cancelled-stream expected cost uses the defined byte estimator;
it is not a real provider invoice. Redis spend is not lowered to incomplete logs; upward adjustment
to a larger database sum always records drift above tolerance.

Ruff, formatting and strict mypy pass. Migration 0004 passed isolated upgrade / downgrade to 0003 /
upgrade verification. The final-source local Linux suite passed **400 tests** with
**99.9662% total coverage** (all new modules 100%), above Phase 4's
99.9562%. A focused Windows run passed 24 tests. Paid-log rebuild, negative-drift adjustment,
ingress-deadline preservation, and final totals are recorded in `backend/phase5-test-output.txt`
and `backend/phase5-verification.json`.
[Hosted source CI](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/48003910391) passed Python
3.11, 3.12, 3.13 plus Compose migration/official-SDK smoke tests. Latest branch CI is reported at delivery.

Review the estimate-based hard-budget bound: admission can reserve past the budget, then blocks new
requests until reconciled. The bound by in-flight reservations assumes actual usage does not exceed
those estimates. A strict invoiced-cost bound would require stronger upstream usage bounds or stopping
requests already in flight, conflicting with the prescribed behavior. Budgets default to soft;
unknown provider charges for failed attempts remain outside this ledger.


### Phase 5.1 Redis performance work

The original Phase 5 250 ms measurement above is historical evidence of the regression,
not the Phase 5.1 reference. The command and connect deadlines remain **25 ms**.

An initialized request now uses one `EVALSHA` for admission (all four rate buckets and
budget reservation in one transaction), then one for settlement. A missing budget counter
still needs the existing locked database rebuild and a retry; this is explicitly outside
that two-command hot-path bound. With unlimited effective limits and no budget, both calls
are skipped. Effective limits are cached with the auth snapshot and refreshed by the existing
local and pub/sub invalidations.

For ordinary responses, settlement runs in shielded ASGI cleanup after the final response
body is sent; streamed responses settle on completion or disconnect. Request logging follows
settlement, including when settlement must be queued for retry. Failed settlements enter a
bounded in-process retry queue, with three attempts spaced by the guard cooldown. Overflow,
exhaustion, and shutdown with pending work are logged and counted. A retry distinguishes an
already committed script from a pending repair. Logged costs are repaired against the database
sum, recording a reconciled adjustment; unlogged costs are charged directly. A crashed process
can still lose its local retry queue: reservation expiry and periodic database reconciliation
remain the fallback, with the existing best-effort logging limitation.

```mermaid
flowchart LR
    A[Authenticate] --> R[One Lua admission: rate then budget]
    R --> P[Execute provider and retries]
    P --> S[Send ordinary response]
    S --> F[One Lua TPM and budget settlement]
    P --> T[Stream end or disconnect]
    T --> F
    F --> L[Submit request log]
    F -->|Redis failure| Q[Bounded retry and recorded drift repair]
```

The foreground pool is created once and pre-warmed at startup, using the same short deadlines.
A separate small pool serves maintenance and pub/sub; the subscription waits for messages
rather than waking every 10 ms. Script sources are loaded once and shared between runtimes;
`NOSCRIPT` alone triggers the existing `EVAL` fallback. The hiredis parser is installed via
`redis[hiredis]`.

Ready admission/settlement commands are coalesced on the next event-loop turn, at most 64 per
nontransactional pipeline. Each request still executes its own atomic Lua script; no request
waits for a batching timer. One pipeline stays in flight while ready commands collect for the next
batch. A persistent I/O worker and one Redis connection isolate socket progress from HTTP event-loop
CPU work, avoiding competition between several small pipelines. That connection is also
pre-warmed when `REDIS_PREWARM_CONNECTIONS` is positive. Socket read and connect
timeouts remain 25 ms. A separate single resolver worker bounds hostname lookup by the connect
deadline; it does not retain DNS answers, and TLS continues validating the configured hostname.
An OS DNS call already running cannot be cancelled, but it cannot block a request or create an
unbounded number of resolver threads. Shutdown waits for that resolver to finish. Failed writes
retain the existing uncertain-outcome, reservation-expiry, retry, and database-repair semantics.
Redis deadlines apply to transport work; time waiting for the HTTP loop or the next pipeline
also consumes the existing ingress request deadline. An overloaded HTTP worker therefore has
no separate 25 ms wall-clock latency guarantee.

| New setting | Default | Meaning |
| --- | --- | --- |
| `REDIS_PREWARM_CONNECTIONS` | 40 | Warm the async/control pool up to this count and the single script connection; 0 disables |
| `REDIS_BACKGROUND_POOL_SIZE` | 4 | Separate maintenance and pub/sub pool size |
| `REDIS_RECONCILE_QUEUE_SIZE` | 10000 | Maximum locally queued failed settlements |

`GET /admin/redis?limit=50` requires `ADMIN_TOKEN` and returns bounded recent per-request
command counts, Redis wait milliseconds, and phases (`before_provider`, `after_provider`,
`after_response`), plus runtime/accounting counters. It records operation names, never command
arguments, API keys, URLs, request bodies, or credentials. The recent-request ring holds 1000
entries; the query limit is 1 through 100. Background and startup commands contribute to aggregate
counters, not the per-request happy-path bound.

Diagnosis on this machine: API processes run on the Windows host, Redis 7 Alpine in Docker
Desktop's WSL2 Linux backend through published port 56379. A process inside the Compose
network reaches `redis:6379`. Unloaded 1000-PING results (milliseconds):

| Path / loop | p50 | p95 | p99 |
| --- | ---: | ---: | ---: |
| Windows host, benchmark selector loop | 0.556 | 0.929 | 1.408 |
| Windows host, native Proactor loop | 0.859 | 7.629 | 25.259 |
| Inside Compose network | 0.084 | 0.336 | 0.673 |

The Proactor run overlapped container startup and shows environment variability, not an
isolated event-loop comparison. Original admission and completion each performed rate Lua,
budget existence/lock Lua, and budget Lua: **six synchronous commands before an ordinary
response**, including two redundant existence checks. Unlimited/no-budget requests still made
two calls. Pool acquisition serializes connection validation and reconnects under a lock;
cold connections and timeout-triggered reconnects caused a queue and guard activation under
load. A healthy instrumented pre-warmed original-path window averaged 49.9 ms awaiting Redis,
only 0.15 ms acquiring the pool, and 70.2 ms total handler time. Unloaded round trips explain
about 3.7 ms for six calls; server Lua averaged about 0.1 ms per EVALSHA and SLOWLOG had no
entry above 10 ms. Thus network distance and Lua CPU alone do not explain the historical
229 ms increase. Its exact split cannot be recovered from an uninstrumented 250 ms run.
No per-request client creation, script reload storm, or blocking application I/O was found.
Asyncio debug traceback filesystem costs were excluded from the normal profile.

Raw diagnostics are retained under `backend/redis-rtt-*.json`, `redis-profile*.json`, and
`redis-stage-*.json`. Stage runs that activate fail-open are diagnostic failures, not valid
performance comparisons. Caching and all later phases remain deferred.

### Phase 5.1 final measurements: acceptance remains incomplete

The implementation and functional checks are complete, but **the strict performance/accuracy
gate is not fully passed on this machine**. Both 200-request headline comparisons have zero
fail-open events. Higher load and several host accuracy trials still encounter real timeouts.
The timeout remains 25 ms, fail-open behavior remains enabled, and AOF durability was retained.
Failed trials are included in the raw files and are not used to claim a performance improvement.

Application source: `8fe5e3e`, compared with the clean Phase 4 checkout
`1d6a47301b131c1d32b57f4dd71f0626f3862df4`. Each scenario alternates five pairs, reversing the
build order between successive pairs. Both builds use the same interpreter, loop, mock model,
prices, configuration, authentication warmup, logging, and HTTP load generator within a topology.
Warmup is three requests per worker. Budget counters are initialized before measuring the
documented hot path, as they are when the administrative budget API configures a budget.
No measured request is retried or filtered. Idempotent benchmark setup/cleanup scans may retry
with the same 25 ms timeout. Host verification resumed after an unmeasured cleanup timeout;
all five original headline pairs were retained, with the resume command recorded in the JSON.

This is Windows 11 build 26300, Docker Desktop 4.77.0.228796, its WSL2 Linux backend
6.6.87.2-microsoft-standard-WSL2, and Redis 7.4.10 Alpine with AOF/`appendfsync everysec`.
Docker reports 18 CPUs and approximately 7.47 GiB available memory.

* **Topology A:** API workers and the HTTP generator run inside the Compose network, using
  `redis:6379`, Python 3.12.16 and uvloop. Both source trees and intermediate results are on the
  container's Linux filesystem; raw results are copied out afterward. The benchmark container
  uses UID 0 only to control the local Redis outage through Docker's socket. The production
  runtime image continues to use UID 10001. Development Windows bind-mount runs remain as
  separate diagnostics, not the production reference.
* **Topology B:** API workers and the generator run on the Windows host, using Redis's published
  `127.0.0.1:56379` port, Python 3.12.10 and the existing selector/perf-counter benchmark loop.
  Intermediate results are staged in Windows TEMP before copying into the workspace.

These are separate comparisons; differences between their absolute numbers also include the
Windows/Linux interpreter and scheduling environments. **Topology A is the production reference.**
Deploy the API with Redis on a private Linux network and reliable low-latency persistent storage,
with application code in the image rather than a Windows development bind mount. Network
placement alone cannot cure a storage stall.

Final same-session 1,000-sample PING probes, milliseconds:

| Process to Redis | p50 | p95 | p99 | Mean |
| --- | ---: | ---: | ---: | ---: |
| Windows host through published port | 0.664 | 1.530 | 3.007 | 0.914 |
| Process inside Compose network | 0.167 | 0.377 | 0.658 | 0.205 |

Transport probes use an explicitly recorded one-second observation timeout to avoid censoring
the latency distribution at 25 ms. Every application benchmark retains 25 ms command/connect
settings. Raw samples are in `backend/redis-rtt-final-host.json` and
`backend/redis-rtt-final-compose.json`.

| Change, measured separately during diagnosis | Observed effect |
| --- | --- |
| hiredis parser | 61.785 ms diagnostic HTTP mean; 186 skipped admissions; invalid performance comparison |
| Startup pool prewarming | 253.944 ms diagnostic mean; 178 skipped admissions; connection warming alone was insufficient |
| Combined admission/settlement Lua | Six commands became two; 65.245 ms diagnostic mean, 140 skipped admissions; still invalid |
| Settlement after response and no-op bypass | One command before delivery, one afterward; zero for unlimited/no-budget. Diagnostic mean 151.578 ms, 100 skipped admissions |
| Separate background pool and quiet pub/sub | Diagnostic mean 127.605 ms, 196 skipped admissions; did not resolve request-loop contention alone |
| Isolated socket I/O, four-worker prototype | One paired C20 trial: Phase 4 29.007 ms, candidate 40.449 ms; zero Redis errors. At C50, tiny pipelines still contended |
| One in-flight pipeline | C50 diagnostic pair: 66.351 to 67.674 ms; zero errors. Average commands per batch increased from about 2 to 8.36; worker CPU fell from about 2.60 to 1.28 ms/request |
| Bound DNS lookup during reconnect | Removed the observed several-second reconnect stall; final A outage p95 9.195 ms, versus 3,627.972 ms in the unbounded-DNS diagnostic |
| Linux-local source/result staging for A | Final C20 comparison: +3.709 ms paired mean, zero fail-open. C50 still exposed a Redis AOF storage stall |

Early single-change diagnostics had fail-open traffic and differing scheduling noise: their means
are retained observations, **not causal estimates of each optimization's speedup**. The final paired
tables below are the qualified comparisons. The I/O, DNS, and coalescing prototypes and failures
are retained in the `backend/benchmark-phase51-*.json` files.

Each headline table pools five trials per revision. Throughput is total requests divided by
total measured time. Confidence intervals use the five paired mean differences and Student-t
with four degrees of freedom. Five pairs leave substantial uncertainty; the intervals do not
establish a strict five-millisecond upper bound.

| Topology A | Mean ms | p50 ms | p95 ms | req/s | Fail-open |
| --- | ---: | ---: | ---: | ---: | ---: |
| 200/C20, Phase 4 | 31.439 | 24.528 | 80.373 | 592.433 | 0 |
| 200/C20, Phase 5.1 | 35.148 | 30.128 | 76.428 | 534.581 | 0 |
| 1000/C50, Phase 4 | 75.190 | 54.264 | 201.098 | 629.447 | 0 |
| 1000/C50, Phase 5.1 — invalid enforcement | 74.093 | 62.976 | 145.232 | 640.474 | 2 |

A C20 paired difference: **+3.709 ms, 95% interval [-2.807, 10.224] ms**.
A C50 observed difference: -1.097 ms, interval [-16.567, 14.373] ms; **not a valid enforced
performance result**, because one transport failure affected 13 logical commands and two
admissions skipped enforcement.

| Topology B | Mean ms | p50 ms | p95 ms | req/s | Fail-open |
| --- | ---: | ---: | ---: | ---: | ---: |
| 200/C20, Phase 4 | 34.108 | 26.366 | 88.785 | 539.756 | 0 |
| 200/C20, Phase 5.1 | 37.437 | 30.898 | 86.383 | 501.297 | 0 |
| 1000/C50, Phase 4 | 77.386 | 54.314 | 225.505 | 617.829 | 0 |
| 1000/C50, Phase 5.1 — invalid enforcement | 94.054 | 81.839 | 180.834 | 495.981 | 1396 |

B C20 paired difference: **+3.329 ms, 95% interval [-0.334, 6.992] ms**.
B C50 observed difference: +16.667 ms, interval [9.778, 23.556] ms; **invalid enforcement**.
There were 136 logical Redis errors. Recorded transport failures waited approximately 30–48 ms
before returning the 25 ms socket timeout under Windows scheduling. The concurrent Redis-local
CLI probe remained much faster (maximum 9 ms across its recorded ranges); unloaded PING cannot
predict this loaded host path. Its network/virtualization versus scheduling split is unresolved.

The remaining A failure is precisely correlated: a client read timeout finished at Unix time
1796746467.189, and `LATENCY HISTORY aof-write` records **46 ms at 1796746467**. SLOWLOG was empty
at its measured 10 ms threshold; the stall was in persistence, not a slow Lua script. The A
high-load Lua average was approximately 0.10 ms per EVALSHA. Evidence is saved in
`backend/redis-server-disk-stall.json`. Redis-local `--latency-history` observations during the
host high-load session are in `backend/redis-cli-latency-final.txt`. A 25 ms client cannot await
a 46 ms server pause while also maintaining the prescribed timeout; the required fail-open
policy then relaxes enforcement. No timeout or durability setting was changed to conceal this.

#### Latency decomposition

Six unloaded round trips using the final probes would cost approximately 5.48 ms on the host
or 1.23 ms inside Compose: about 4.25 ms of network-placement difference. These are estimates
of uncomplicated transport, not a retrospective allocation of the historical 229 ms regression.
The earlier instrumented path showed 49.9 ms waiting on Redis versus roughly 3.7 ms of unloaded
transport in that diagnostic window. Pool reconnects, scheduling, sequential calls, and request
CPU amplified the latency. The historical uninstrumented 250 ms session cannot be uniquely
split into those components and is not used as the new reference.

| C20 model component | A, ms | B, ms |
| --- | ---: | ---: |
| Two calls times unloaded mean RTT, total transport work | 0.411 | 1.828 |
| Measured incremental worker CPU/request | 0.511 | 0.344 |
| One critical-path RTT plus incremental CPU, uncontended lower estimate | 0.716 | 1.258 |
| Observed admission wait, including queueing and notification | 7.779 | 7.582 |
| Observed mean transport batch wall time, including warmup | 1.331 | 2.111 |
| Actual paired HTTP overhead | 3.709 | 3.329 |
| Closed-load throughput/Little's-law consistency estimate | 3.653 | 2.843 |

The simple RTT-plus-CPU estimate alone underpredicts loaded HTTP latency by about 2.99 ms in A
and 2.07 ms in B; batching and loop/executor queueing must be included. Redis waits overlap
other requests and post-response settlement, so summing them directly into response latency
would double-count work. Throughput and response-time differences are consistent within finite
trial effects; that is a consistency check, not independent proof of a unique causal split.
The remaining host overhead and instability are reported explicitly rather than assigned
entirely to unloaded network RTT.

#### Accuracy, outage, and accounting

Each burst offers 500 requests at concurrency 40. Allowed bounds include measured refill.
TPM rows show actual admitted tokens, with two tokens per successful mock request.

| Topology / burst / workers | Admitted requests | Actual tokens if TPM | Allowed bound | Skipped enforcement |
| --- | ---: | ---: | ---: | ---: |
| A / RPM / 1 | 101 | — | 101 requests | 0 |
| A / RPM / 2 | 101 | — | 101 requests | 0 |
| A / TPM / 1 | 98 | 196 | 202 tokens | 0 |
| A / TPM / 2 | 98 | 196 | 202 tokens | 0 |
| B / RPM / 1 | 101 | — | 101 requests | 0 |
| B / RPM / 2 — failed | 474 | — | 101 requests | 374 |
| B / TPM / 1 — failed | 462 | 924 | 202 tokens | 406 |
| B / TPM / 2 — failed | 196 | 392 | 203 tokens | 98 |

The host failures are real quota bypass during fail-open, not a passing accuracy result. Atomic
Lua tests, including fixed-clock bursts, every key/tenant RPM/TPM rejection combination, soft/hard
budgets, concurrent instances, and all-or-nothing rejection, pass. They establish correctness
while Redis is available; they do not make the failed host enforcement-availability gate pass.

| Default-timeout outage | A | B |
| --- | ---: | ---: |
| Client errors during outage | 0 / 148 | 0 / 80 |
| Baseline p95, ms | 11.006 | 18.456 |
| Outage p95, ms | 9.195 | 24.268 |
| First observed active guard after kill, seconds | 0.199 | 0.415 |
| First enforced response after Redis is reachable, seconds | 0.036 | 0.253 |
| Kill through confirmed Redis availability, seconds | 7.432 | 4.409 |
| Pre-repair Redis minus database spend, integer units | -31800 | -23700 |
| Drift after recorded repair, integer units | 0 | 0 |

The requested hold is three seconds; actual unavailability also includes Docker restart and
DNS/reconnection time. All baseline/outage/recovered responses succeeded. Missing fail-open
spend was explicitly adjusted from persisted request logs, then a second reconciliation
confirmed equality. For the independent workload of 20 successes, five provider failures and
five cancelled streams, **expected = Redis = database = USD 0.00011500 in both topologies**.
This uses the documented partial-stream estimator and integer accounting, not provider invoices.

Local validation: **449 passed**, total execution coverage **99.9702%**, and **100% on every
changed application module**, above the previous total. Ruff, formatting and strict mypy pass.
[Application-source hosted CI](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/48101379281)
passed Python 3.11/3.12/3.13, the expanded module coverage gate, Compose migrations, and the
official SDK smoke test. The latest branch check is reported at delivery.

| Acceptance item | Result |
| --- | --- |
| 1. Root cause supported by measurements | Pass with limitation: historical 229 ms cannot be uniquely decomposed; current CPU/queueing and the matched AOF stall are measured |
| 2. At most one command before provider and one afterward; zero for no-op | Pass, asserted in HTTP tests, including stream and unexpected-error ordering |
| 3. Default-timeout headline comparison, zero fail-open, few-ms mean overhead | Pass for 200/C20: A +3.709 ms and B +3.329 ms; intervals above remain wide. Higher-load zero-fail-open gate fails |
| 4. Rate and budget accuracy | Partial: A rate accuracy and both budget totals pass; B rate accuracy fails under transport timeouts/fail-open |
| 5. Outage serving availability and local guard | Pass: zero client errors; measured tail/guard/recovery values above |
| 6. Existing behavior, new tests, Ruff, mypy, local and hosted suite | Pass |
| 7. README, call design, failure handling, both topologies and raw data | Pass |

**Phase 5.1 is not marked accepted.** The remaining gate requires resolving the local Redis
persistence/host-path latency or repeating qualification on infrastructure that meets the
25 ms transport deadline; increasing timeouts or weakening AOF is not the fix. Review the single
pipeline's shared transport-failure scope and queueing trade-off, the two transport threads
(I/O plus resolver), and the bounded in-process settlement retry queue/crash fallback.

Combined results, full PING samples, decomposition, environment and explicit failed gates:
[`backend/phase51-verification.json`](backend/phase51-verification.json).
Raw request-level files:
[`A 200/C20`](backend/benchmark-phase51-final-compose.json),
[`A 1000/C50`](backend/benchmark-phase51-final-high-compose.json),
[`B 200/C20 and resumed verification`](backend/benchmark-phase51-final-host.json), and
[`B 1000/C50`](backend/benchmark-phase51-final-high-host.json).

Reproduce the runner with a clean Phase 4 worktree, without simultaneous tests or benchmarks:

```powershell
git worktree add --detach ../llm-gateway-phase4 1d6a473
docker compose up -d --wait postgres redis
docker compose --profile test build tests
$phase4Backend = (Resolve-Path '../llm-gateway-phase4/backend').Path
# A: Linux-local code/results, with Docker control only for the explicit outage scenario.
docker compose --profile test run --rm --user 0:0 --volume /var/run/docker.sock:/var/run/docker.sock --env BENCHMARK_DOCKER_SOCKET=/var/run/docker.sock --volume "${phase4Backend}:/phase4:ro" --entrypoint /bin/sh tests -c 'mkdir /tmp/current /tmp/baseline && cp -r /workspace/app /workspace/scripts /workspace/models.yaml /tmp/current/ && cp -r /phase4/app /phase4/scripts /phase4/models.yaml /tmp/baseline/ && cd /tmp/current && /app/.venv/bin/python -m scripts.benchmark_phase51 --phase4-source /tmp/baseline --topology A --output /tmp/result.json; result=$?; cp /tmp/result.json /workspace/benchmark-phase51-final-compose.json; exit $result'
# B: run from backend; use --happy-only --requests 1000 --concurrency 50 for higher load.
Set-Location backend
$phase51Output = Join-Path $env:TEMP 'benchmark-phase51-final-host.json'
uv run --frozen python -m scripts.benchmark_phase51 --phase4-source ../../llm-gateway-phase4/backend --topology B --output $phase51Output
Copy-Item -LiteralPath $phase51Output -Destination benchmark-phase51-final-host.json
uv run --frozen python -m scripts.report_phase51
```

Use the same A command with `--happy-only --requests 1000 --concurrency 50` and the high-load
output filename for its second scenario. The outage runner deliberately kills/restarts this
development Redis service. The reporter expects all four final filenames, retains failed trials,
and does not convert invalid enforcement measurements into a passing performance reference.


## Phase 6: opt-in exact and semantic caching

Tenant caches default to `off`. Enable `exact` for disposable Redis responses or `semantic`
for Redis plus tenant-filtered pgvector retrieval. Cached content is privacy-sensitive: opting
in stores prompts indirectly as embeddings and stores response content until TTL/eviction.
The no-op `MatchGuard` is the Phase 7 extension point; 0.95 is an uncalibrated placeholder.

```mermaid
flowchart LR
  Auth[Authenticate] --> Admission[RPM / TPM / budget admission]
  Admission --> Policy[Eligibility and tenant scope]
  Policy --> Exact[One cache Redis GET]
  Exact -->|miss, single turn semantic| Vector[Bounded CPU embedding + pgvector query]
  Exact -->|hit| Deliver[Deliver JSON or SSE]
  Vector -->|hit| Deliver
  Vector -->|miss / timeout / error| Execute[Existing retry / fallback executor]
  Policy -->|off / skip / bypass| Execute
  Execute --> Deliver
  Deliver --> Settle[Existing zero-cost hit settlement]
  Deliver --> Queue[Bounded background cache writer]
```

Admission is unchanged and always precedes cache lookup. A hit consumes RPM, returns the
original client-visible usage, and settles actual tokens/cost to zero, releasing TPM and budget
reservations. A hard budget block happens before lookup and can therefore reject a cache hit.
Normal requests settle after delivery; streams settle at stream end/cancellation as before.
The writer only receives normally delivered, successful, complete responses. Cancellation,
provider errors, partial streams and truncated completions never create reusable entries.

Cache keys are `v1:<tenant UUID>:<SHA-256>` of sorted canonical UTF-8 JSON: tenant, scope,
requested model alias, every message role/content, temperature, top_p, max_tokens, stop, seed,
response_format and both penalties. Stream options and unknown fields are excluded. `user`
only matters under user scope; missing users are skipped in that scope. The context fingerprint
removes only the last user message. Semantic retrieval is limited to system messages followed
by exactly one user message. Multi-turn requests use exact caching only: changing prior turns
would alter the meaning of a semantically similar final question. Original upstream model and
deployment remain entry metadata; aliases never share keys.

Eligible requests require explicit temperature <= `CACHE_MAX_TEMPERATURE` and text-only input.
Skip reasons include `cache_disabled`, `model_cache_disabled`, `tools_present`, `tool_results`,
`non_text_content`, `multiple_choices`, `logprobs`, `audio`, `temperature_missing`,
`temperature_too_high`, `scope_requires_user`, `input_too_long`, and
`uncanonicalizable_request`. User scope uses the caller-provided OpenAI `user` identifier
within its authenticated tenant. Applications that serve several users should supply that
identifier from their own authenticated user context. Responses must contain
one nonempty text choice finishing with `stop`, no tool calls and fit the size limit;
`response_tools`, `response_finish_reason`, `response_empty`, `response_too_large`,
`response_error`, and `response_incomplete` explain rejected stores. Cache-control: `no-cache`
skips lookup but allows storage, `no-store` allows
lookup but prevents storage/read-through, and `bypass` skips both. Unknown values warn and
are ignored. Hit headers are `hit-exact` / `hit-semantic`, age and optional similarity; misses,
bypasses and skips are labeled too. Cached SSE has a new ID/time, configurable content chunks,
a stop chunk, optional original usage chunk and `[DONE]`, without artificial delay.

`redis-cache` is a physically separate Redis instance with allkeys-lru and a configurable
memory cap, no AOF/RDB. The accounting Redis must never evict ledger keys. Compressed JSON
holds response and metadata; expiry is checked in both Redis TTL and payload. Exact hits add
one GET before delivery and no database query. Semantic misses add one embedding and two application SQL
statements (transaction-local HNSW/deadline settings, then top-1 query), plus the existing
SQLAlchemy pool's `SELECT 1` pre-ping on a reused connection, never another Redis
read. Disabled caching adds zero cache I/O. Admission/settlement retain their existing one-call
budgets. Background writes and semantic hit touches are outside these request-path counts.

Semantic rows use JSONB for the response: PostgreSQL TOAST compresses large values and JSONB
keeps migrations/inspection straightforward. Redis uses zlib separately. `cache_entries` has a
unique tenant/scope/request-hash constraint, HNSW cosine index, context and expiry indexes,
embedding model+dimension metadata and original cost/usage/producer/source-request metadata.
The pinned Compose pgvector image provides 0.8.7 (>=0.8.0). Queries enable iterative HNSW
`strict_order`, ef_search=200 and max_scan_tuples=100000 to reduce post-filter losses. ANN is
still approximate and bounded by lookup time/scan budget; it can miss entries. It cannot relax
any tenant, scope, alias, context, model-space or expiry predicate.

The optional `semantic` dependency group uses CPU-only torch. Docker builds bake MiniLM
weights; runtime is offline and loads local files only. One startup-loaded model runs in a
dedicated bounded thread pool with torch intra-op threads limited to one, normalized vectors,
a small in-process LRU and one embedding reused for lookup/store. A lookup timeout cancels
inference that is still queued. Inference already running retains its worker slot until it
returns. CI uses the deterministic
hash fake (not a model-quality substitute); the manual Real CPU embedder workflow installs the
optional group and checks real paraphrases. The writer batches upserts, records queue drops,
flushes on shutdown and fails open on storage errors. Cleanup deletes expired/least-recently
used semantic rows in small SKIP LOCKED batches; the per-tenant maximum is enforced eventually.

| Failure | Request behavior | Diagnostic |
| --- | --- | --- |
| Cache Redis unavailable / >25 ms | Miss; local cooldown guard skips later commands | cache Redis errors / guard_skipped |
| Embedding or vector query >150 ms | Miss and provider execution | lookup_timeouts |
| Embedding queue full | Miss and provider execution | embedder_queue_full |
| Vector query / corrupt value / guard error | Miss and provider execution | lookup_errors |
| Writer queue full | Response delivered; entry dropped | queue_drops |
| Background DB/Redis failure | Response delivered; cache write dropped | writer_db_errors / writer_redis_errors |
| Shutdown flush exceeds budget | Remaining cache work dropped | shutdown_drops |

Unlike accounting reconciliation, cache writes are best effort and need no durable retry: a
lost entry only causes a later provider call. Request logs keep cache status, reason, entry ID,
similarity and saved tokens/cost; cached usage and tenant cost in those logs are zero.
`PATCH /admin/tenants/{id}/cache` accepts mode, scope, ttl and threshold (null TTL/threshold
restore defaults), evicts auth snapshots locally and via existing pub/sub. `GET /admin/cache/stats`
supports tenant_id/model/from/to/group_by=day|model|tenant, aggregates savings and skip reasons,
reports storage metadata plus process-local queue/error/embedding diagnostics. Exact-only
inventory scans are admin-only, may be incomplete during failures/concurrent expiry, and return
no content. `GET /admin/usage` includes cache_hit_rate and saved_cost.

Deferred to later phases: calibrated thresholds, risky-match
rules, time-sensitivity detection, invalidation tooling, routing, evaluation and observability.
No cache-content listing or invalidation API is introduced here.

### Cache configuration

All settings are environment variables; durations are seconds unless the name ends in `_MS`.
Tenant `cache_mode` overrides `CACHE_DEFAULT_MODE` at creation, scope defaults to `tenant`,
and nullable tenant TTL/threshold use the environment defaults. Existing tenants stay off.

| Setting | Default | Purpose |
| --- | --- | --- |
| `CACHE_DEFAULT_MODE` | `off` | New tenant default: off, exact, semantic |
| `CACHE_REDIS_URL` | `redis://127.0.0.1:56380/0` | Disposable response cache, separate from ledger Redis |
| `CACHE_REDIS_PREFIX` | `cache` | Namespace for versioned exact keys |
| `CACHE_COMMAND_TIMEOUT` | `0.025` | Cache Redis command/connect deadline |
| `CACHE_ERROR_THRESHOLD` | `3` | Failures before local guard opens |
| `CACHE_COOLDOWN_SECONDS` | `1` | Local guard cooldown |
| `CACHE_MAX_TEMPERATURE` | `0.2` | Explicit temperature ceiling |
| `CACHE_MAX_ENTRY_BYTES` | `262144` | Maximum serialized response bytes; bounded stream accumulation |
| `CACHE_DEFAULT_TTL_SECONDS` | `86400` | Entry lifetime, tenant-overridable (1–31536000) |
| `CACHE_SIMILARITY_THRESHOLD` | `0.95` | Uncalibrated threshold, tenant-overridable (0.5–1) |
| `CACHE_LOOKUP_TIMEOUT_MS` | `150` | Total Redis/embedding/vector lookup deadline |
| `CACHE_WRITER_QUEUE_SIZE` | `10000` | Pending cache operations, drop when full |
| `CACHE_WRITER_BATCH_SIZE` | `50` | Maximum operations per writer batch |
| `CACHE_SHUTDOWN_TIMEOUT` | `10` | Maximum shutdown flush wait |
| `CACHE_CLEANUP_INTERVAL` | `60` | Cleanup cadence |
| `CACHE_CLEANUP_BATCH_SIZE` | `500` | Maximum expired and excess rows per cleanup pass each |
| `CACHE_MAX_ENTRIES_PER_TENANT` | `10000` | Eventual semantic-row LRU cap; Redis uses memory eviction |
| `CACHE_HNSW_EF_SEARCH` | `200` | HNSW candidate breadth |
| `CACHE_HNSW_MAX_SCAN_TUPLES` | `100000` | Iterative scan work bound |
| `CACHE_DB_POOL_SIZE` | `20` | Separate semantic lookup pool; writer uses existing DB pool |
| `CACHE_EMBEDDER` | `sentence-transformers` | CPU MiniLM, or deterministic `fake` for tests/dev |
| `CACHE_EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | Embedding-space identity stored with rows |
| `CACHE_MODEL_PATH` | `/opt/models/all-MiniLM-L6-v2` | Baked local model directory; no runtime download |
| `CACHE_EMBEDDING_WORKERS` | auto | Dedicated CPU workers. See Phase 6.1 CPU sizing |
| `CACHE_EMBEDDING_QUEUE_SIZE` | `64` | Pending embedding bound in addition to running workers |
| `CACHE_EMBEDDING_LRU_SIZE` | `1024` | Recent text/vector entries; 0 disables |
| `CACHE_EMBEDDING_MAX_CHARACTERS` | `8192` | Maximum characters per input message |
| `CACHE_STREAM_CHUNK_CHARACTERS` | `64` | Cached SSE content chunk size |
| `CACHE_REDIS_MAXMEMORY` | `256mb` | Compose cache Redis memory cap |
| `CACHE_REDIS_PORT` | `56380` | Compose host port, loopback only |
| `WITH_SEMANTIC` | `true` | Docker build argument; false excludes torch and model weights |

The semantic pool is warmed at startup when semantic tenants exist and when admin enables
semantic mode. Warming happens outside chat requests, avoids connection setup inside the 150 ms
lookup budget, and adds up to `CACHE_DB_POOL_SIZE` database connections per process. Reserve
PostgreSQL connection capacity accordingly. Embedding model changes require matching baked
weights and a distinct model name; the database dimension is fixed at 384 in this phase.

### Enable the demo cache

These Docker commands work in bash and PowerShell:

```sh
docker compose up --build --detach --wait
docker compose exec -T api alembic upgrade head
docker compose exec -T api python -m app.cli seed --semantic-cache
```

Use the returned key. Bash:

```bash
export GATEWAY_TENANT_KEY='<returned key>'
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_TENANT_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"mock-echo","messages":[{"role":"user","content":"hello world"}],"temperature":0.1}'
```

PowerShell:

```powershell
$env:GATEWAY_TENANT_KEY = '<returned key>'
$headers = @{ Authorization = "Bearer $env:GATEWAY_TENANT_KEY" }
$body = @{ model = 'mock-echo'; messages = @(@{ role = 'user'; content = 'hello world' }); temperature = 0.1 } | ConvertTo-Json -Depth 5
Invoke-WebRequest http://localhost:8000/v1/chat/completions -Method Post -Headers $headers -ContentType 'application/json' -Body $body
```

Repeat after the background write finishes for `X-Gateway-Cache: hit-exact`. With semantic mode,
changing the final message to a sufficiently similar prompt can yield `hit-semantic`; 0.95 does
not guarantee that natural paraphrases hit. For streaming add `stream: true` and optionally
`stream_options: {include_usage: true}`. A model entry can declare `cache: false` in `models.yaml`.

For a light development image, bash: `WITH_SEMANTIC=false CACHE_EMBEDDER=fake docker compose up --build -d --wait`.
PowerShell: `$env:WITH_SEMANTIC='false'; $env:CACHE_EMBEDDER='fake'; docker compose up --build -d --wait`.
Fake embeddings establish deterministic functionality, not semantic quality.

### Known semantic risks

The deterministic smoke workload is deliberately small and is not calibration. With the baked
MiniLM model and threshold 0.95, the initial qualification found 1/20 paraphrase hits and 6/20
near-miss false hits. The latter are incorrect reuse decisions despite very high similarity:

| Stored prompt | Different prompt that falsely hits | Similarity |
| --- | --- | ---: |
| Alice paid Bob. | Bob paid Alice. | 0.99313 |
| Translate English to Spanish. | Translate Spanish to English. | 0.99183 |
| Is the drug safe during pregnancy? | Is the drug unsafe during pregnancy? | 0.97333 |
| The budget is 1000 dollars. | The budget is 10000 dollars. | 0.98976 |
| Copy the file from A to B. | Copy the file from B to A. | 0.98845 |
| Use version 1.2. | Use version 2.1. | 0.98605 |

Tenant/context isolation does not establish semantic equivalence. `MatchGuard` intentionally
accepts all matches in Phase 6. Default-off caching and explicit tenant opt-in are required;
exact mode avoids semantic false matches. Phase 7 owns threshold calibration, risky-match
rejection, time-sensitive prompts and invalidation. No PII scrubbing or content encryption at
rest is added here. Redis eviction and TTL are disposable cache behavior, not invalidation tools.

Use an administrator token to update an existing tenant:

```bash
curl -X PATCH "http://localhost:8000/admin/tenants/$TENANT_ID/cache" \
  -H "Authorization: Bearer $ADMIN_TOKEN" -H 'Content-Type: application/json' \
  -d '{"mode":"semantic","scope":"user","ttl":86400,"threshold":0.95}'
```

```powershell
$adminHeaders = @{ Authorization = "Bearer $env:ADMIN_TOKEN" }
$cacheSettings = @{ mode = 'semantic'; scope = 'user'; ttl = 86400; threshold = 0.95 } | ConvertTo-Json
Invoke-RestMethod "http://localhost:8000/admin/tenants/$env:TENANT_ID/cache" -Method Patch -Headers $adminHeaders -ContentType 'application/json' -Body $cacheSettings
Invoke-RestMethod 'http://localhost:8000/admin/cache/stats?group_by=model' -Headers $adminHeaders
```

### Phase 6 qualification

Topology A runs the HTTP load generator and gateway on Linux inside Docker Desktop, with
PostgreSQL and the two Redis instances on the Compose network. The HTTP runs use local MiniLM
CPU inference, a 25 ms Redis socket deadline, and a 150 ms cache lookup budget. Warm auth
removes authentication queries from the measured request path. Logical Redis command counts
include admission and settlement. Redis can pipeline commands from several requests in one
physical round trip. A request with a healthy ledger uses one admission command, at most one
cache GET, and one settlement command after delivery. Background cache writes and touches
have separate lifetimes. SQL counts cover statements the application issues and exclude
transaction protocol and driver pool pre-pings.

#### Paired HTTP overhead

The run paired Phase 5.1 (`90976cc`) with Phase 6 (`8a747cf`) at 200 requests and concurrency
20, with five alternating pairs per mode and a zero-delay mock provider. The table averages the
five trial summaries. Redis and SQL counts are per request. The interval uses a paired
Student t estimate over the five trial mean differences.

| Workload | Build | Mean (ms) | p50 (ms) | p95 (ms) | Requests/s | Redis | SQL |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Cache off | Phase 5.1 | 47.68 | 40.42 | 105.40 | 393.61 | 2 | 0 |
| Cache off | Phase 6 | 45.03 | 37.68 | 96.02 | 418.87 | 2 | 0 |
| Unique prompts | Phase 5.1 | 62.17 | 51.13 | 145.53 | 323.33 | 2 | 0 |
| Unique prompts | Phase 6 semantic misses | 197.72 | 172.06 | 433.89 | 96.03 | 3 | 0.168 |

Cache-off mean difference (Phase 6 minus Phase 5.1) was **-2.65 ms** with a 95% interval
of **[-8.46, +3.16] ms**. The run detected no increase and allows a small overhead. Five
pairs on this host are insufficient to establish a tighter equivalence margin. Semantic
miss overhead was **+135.55 ms** with a 95% interval of **[+116.00, +155.10] ms**.
951 of 1,000 enabled misses reached the lookup deadline under the cold embedding load.
The low average SQL count reflects requests timing out before reaching the vector query.
The cache timed out and handed those requests to the provider. There were zero client
errors or admission fail-open events in the paired trials.

#### Cache hit latency

Each row is a 200-request run at concurrency 20. The semantic run uses a whitespace
variant with identical tokenization, a warmed embedding LRU, and `no-store` to keep
the lookup on the vector path. The exact and semantic rows include any timeout-driven
misses. The 50 ms value is the configured mock provider delay per request.

| Mock delay | Workload | Hits / 200 | Mean (ms) | p50 (ms) | p95 (ms) | Requests/s | SQL/request |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 ms | Unique misses | 0 | 193.02 | 167.26 | 443.64 | 98.58 | 0.17 |
| 0 ms | Exact | 196 | 90.93 | 47.36 | 424.48 | 211.75 | 0 |
| 0 ms | Semantic | 198 | 117.52 | 88.54 | 413.95 | 164.60 | 1.99 |
| 50 ms | Unique misses | 0 | 251.10 | 224.08 | 483.42 | 76.50 | 0.23 |
| 50 ms | Exact | 197 | 77.38 | 47.75 | 327.13 | 247.25 | 0 |
| 50 ms | Semantic | 195 | 130.29 | 91.37 | 504.15 | 149.95 | 1.96 |

Every request in these trials used two logical Redis commands before delivery (admission
and cache GET) and one for settlement. Exact and semantic hits reduced mean latency at both
provider delays. Tail measurements varied on this host, and semantic p95 at 50 ms exceeded
miss p95. All 5,200 timed HTTP requests across the paired and hit trials returned successfully.
See [benchmark-phase6-http-final-compose.json](backend/benchmark-phase6-http-final-compose.json)
for raw samples, command phases, SQL counts, timeout counters and event-loop lag.

#### CPU embedding, vector scaling, and smoke workload

The model run used CPU torch 2.10.0 and Sentence Transformers 5.7.0. Each worker setting
processed 200 distinct prompts at concurrency 20, with no embedding LRU. CPU percentages
are relative to one core. The 18-logical-CPU host used eight threads for the largest pool.
The event-loop probe measured overshoot of a 5 ms timer while inference ran in the pool.

| Workers | Embed p50 / p95 (ms) | Embeddings/s | CPU, one core | Event-loop lag p50 / p95 (ms) |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 242.04 / 264.75 | 81.98 | 102.7% | 0.31 / 1.70 |
| 4 | 395.14 / 753.68 | 41.95 | 164.7% | 0.50 / 1.76 |
| 8 | 925.35 / 1155.06 | 21.39 | 162.8% | 0.92 / 3.23 |

Embedding latency includes time in the worker queue. The default one-worker configuration
had the highest throughput in this session. At concurrency 20, even that configuration can
exceed the lookup budget for new text. Inference stays off the event loop, and CPU contention
can still affect scheduling.

| Entries across 10 tenants | HNSW p50 / p95 (ms) | Brute-force p50 / p95 (ms) | Top-1 recall |
| ---: | ---: | ---: | ---: |
| 1,000 | 3.08 / 6.52 | 1.69 / 2.64 | 30/30 |
| 10,000 | 3.25 / 4.25 | 3.61 / 5.29 | 29/30 |
| 100,000 | 6.27 / 15.87 | 65.10 / 129.88 | 29/30 |

The scaling harness forces HNSW and compares 30 top-1 queries at each scale with a brute-force
oracle. The integration test also exercises filtered HNSW for a five-row tenant with 9,500
closer distractors from 19 other tenants and compares the result with the exact oracle. The
smoke workload scored 1/20 paraphrase hits and 6/20 near-miss false hits at 0.95. The six
individual failures are listed in Known semantic risks above. Embedding samples, raw similarity
scores, and scaling timings are saved in [benchmark-phase6-quality-compose.json](backend/benchmark-phase6-quality-compose.json).

#### Reproduce Topology A

Run against the development services with a dedicated `gateway_test` database. The following
commands work in bash and PowerShell. Run `createdb` once. The two Git archives feed the paired
runner the exact Phase 5.1 source and the checked-out Phase 6 commit. The baked image supplies
the same Python environment, model weights, and CPU runtime to the worker processes.

```sh
docker compose up --detach --wait postgres redis redis-cache
docker compose exec -T postgres createdb -U gateway gateway_test
docker compose build --build-arg WITH_SEMANTIC=true api
docker compose run --detach --no-deps --name gateway-cache-bench --entrypoint sleep api infinity
git archive --format=tar --output=phase51-source.tar 90976cc backend
git archive --format=tar --output=phase6-source.tar HEAD backend
docker cp phase51-source.tar gateway-cache-bench:/tmp/phase51-source.tar
docker cp phase6-source.tar gateway-cache-bench:/tmp/phase6-source.tar
docker exec gateway-cache-bench sh -c 'mkdir -p /tmp/p51 /tmp/p6 && tar -xf /tmp/phase51-source.tar -C /tmp/p51 && tar -xf /tmp/phase6-source.tar -C /tmp/p6'
docker exec --workdir /tmp/p6/backend --env TEST_DATABASE_URL=postgresql+asyncpg://gateway:gateway-dev-password@postgres:5432/gateway_test gateway-cache-bench python -m scripts.benchmark_phase6 --topology A --baseline /tmp/p51/backend --embedder sentence-transformers --output /tmp/http.json
docker cp gateway-cache-bench:/tmp/http.json backend/benchmark-phase6-http-local.json
docker exec --workdir /tmp/p6/backend --env CACHE_QUALITY_OUTPUT=/tmp/quality.json gateway-cache-bench python -m scripts.benchmark_cache_quality
docker cp gateway-cache-bench:/tmp/quality.json backend/benchmark-phase6-quality-local.json
```

To label the raw HTTP output with its source commit, set `P6_REVISION` to `git rev-parse HEAD`
and pass `--env P6_REVISION` to the HTTP `docker exec` command. For bash use
`export P6_REVISION="$(git rev-parse HEAD)"`. For PowerShell use
`$env:P6_REVISION = git rev-parse HEAD`.

## Phase 6.1 semantic lookup performance

Redis exact lookup still runs first. After a Redis miss, semantic admission estimates
the remaining service time of the running batch, outstanding work and time for a forward
pass. A lookup that cannot fit the embedding budget continues to the provider immediately
with `embedder_busy` recorded on the miss. Each accepted lookup has separate embedding
and vector timers under the existing overall deadline. The vector budget includes pool
acquisition and the transaction. When it expires, cancellation cleanup runs on its own
bounded task. The gateway checks the absolute stage deadline before caching an embedding
or accepting a semantic match. An OS scheduling or event-loop stall can still delay
the provider fallback.

Lookup embeddings take priority over store embeddings. The writer reuses a completed
lookup vector. An idle, closed embedder can compute a missing store vector at low priority.
Expired lookups with unfinished inference skip semantic storage, and their responses
can still populate Redis. The queue removes cancelled work before inference and discards
results from abandoned in-flight jobs. Dedicated inference threads keep the CPU work
off the event loop. Micro-batches preserve input order and dispatch at the earliest of
the window, the batch size limit, and the latest estimated start for any pending deadline.
The embedding LRU folds whitespace and case for ASCII inputs to uncased MiniLM. Exact
keys, semantic fingerprints, and request text retain their original representation.

```mermaid
stateDiagram-v2
    [*] --> Closed
    Closed --> Closed: Successful lookup resets failure streak
    Closed --> Open: Consecutive sheds, timeouts or errors reach threshold
    Open --> Open: Skip semantic lookups during cooldown
    Open --> HalfOpen: Cooldown expires and a lookup takes a probe slot
    HalfOpen --> Closed: All probes succeed and reset cooldown
    HalfOpen --> Open: A probe fails and doubles cooldown up to cap
```

| Setting | Default | Meaning |
| --- | --- | --- |
| `CACHE_SEMANTIC_MAX_WAIT_MS` | 40 | Queue wait plus inference budget |
| `CACHE_SEMANTIC_VECTOR_TIMEOUT_MS` | 35 | Pool acquisition and vector-query budget |
| `CACHE_SEMANTIC_GUARD_FAILURES` | 8 | Consecutive degradation events required to open the guard |
| `CACHE_SEMANTIC_GUARD_WINDOW_MS` | 1,000 | Window for the consecutive event count |
| `CACHE_SEMANTIC_GUARD_COOLDOWN_MS` | 100 | First cooldown |
| `CACHE_SEMANTIC_GUARD_MAX_MS` | 1,600 | Cooldown ceiling |
| `CACHE_SEMANTIC_GUARD_PROBES` | 1 | Half-open probe allowance |
| `CACHE_EMBEDDING_INTRAOP_THREADS` | 1 | Torch intra-op threads |
| `CACHE_EMBEDDING_INTEROP_THREADS` | 1 | Torch inter-op threads per process |
| `CACHE_EMBED_BATCH_WINDOW_MS` | 3 | Maximum scheduled collection window |
| `CACHE_EMBED_BATCH_MAX` | 8 | Maximum texts per forward pass |

The API takes the lower of CPU affinity and the cgroup v2 CPU quota. Automatic sizing
reserves capacity for the API and caps embedding workers at two. A one-core container
shares that core. For multiple API processes, each process has its own model, queue,
guard and worker budget. Start with one intra-op and one inter-op thread. Size workers
across processes against the container's effective cores and validate against the
expected prompt lengths and arrival rate.

`GET /admin/cache/stats` reports process-local attempts, completions, sheds, timeouts,
errors, skipped stores, queue depth, abandoned work, a lookup-duration histogram, and
stage percentiles. Request logs retain `embedder_busy`, `embedder_guard_open`, and
`lookup_timeout` on the applicable misses.

The lookup histogram covers semantic-eligible requests that miss Redis, including
requests that expire or fail during the Redis read. Its timer starts before Redis.
The attempted counter starts at semantic admission. Exact results must pass the
overall deadline check after the Redis read and after match validation. The
historical histograms below counted only requests that reached semantic admission.

### Baseline diagnosis

The Docker Desktop Linux guest exposed 18 CPUs in its affinity mask and cpuset, with
`cpu.max = max 100000` and zero cgroup throttling. The WSL2 guest reported about 7.47 GiB
of memory. The API container set no tighter CPU or memory limit. Phase 6 used one embedding
worker, one Torch intra-op thread, and nine inter-op threads with Torch 2.10.0+cpu.

| Phase 6 C20 diagnostic stage | Samples | p50 ms | p95 ms | Max ms |
| --- | ---: | ---: | ---: | ---: |
| Full cache lookup | 200 | 151.36 | 451.42 | 465.13 |
| Executor wait for jobs that started | 33 | 121.18 | 138.38 | 139.80 |
| Inference for jobs that started | 33 | 49.48 | 128.82 | 379.42 |
| Vector stage including pool acquisition | 10 | 23.34 | 32.16 | 36.14 |

195 lookups timed out. The executor cancelled 167 queued jobs before they started. Zero
jobs started after their lookup ended. Another 21 jobs finished after their caller stopped
waiting, consuming 1.59 worker-seconds after the caller ended. The unbounded wait at admission,
slow work under load, and timer scheduling jitter explain the long miss path.

The unloaded CPU matrix covers one, two and four Torch threads, MiniLM's default
256 tokens and the proposed 128-token cap, and batch sizes 1, 4, 8 and 16. Each configuration
has 15 forward-pass samples. Larger mixed-length batches pad short texts to the longest
text in the batch. The token cap changes embedding vectors for long inputs, so the
gateway retains the model's original limit.

Each cell shows per-text milliseconds and texts per second. The batch-one input
is shorter than the mixed-length inputs in the larger batches.

| Torch intra-op threads | Token cap | Batch 1 | Batch 4 | Batch 8 | Batch 16 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 256 | 17.07 / 58.59 | 66.18 / 15.11 | 70.93 / 14.10 | 97.25 / 10.28 |
| 1 | 128 | 14.72 / 67.94 | 44.04 / 22.71 | 41.57 / 24.05 | 44.27 / 22.59 |
| 2 | 256 | 12.03 / 83.10 | 45.79 / 21.84 | 47.18 / 21.20 | 60.16 / 16.62 |
| 2 | 128 | 11.44 / 87.39 | 33.22 / 30.10 | 35.49 / 28.18 | 33.43 / 29.92 |
| 4 | 256 | 14.42 / 69.36 | 41.37 / 24.17 | 46.09 / 21.70 | 65.87 / 15.18 |
| 4 | 128 | 21.95 / 45.55 | 37.54 / 26.64 | 32.87 / 30.42 | 28.29 / 35.35 |

The evaluated dynamic-int8 ONNX export gave 1.76–2.51× throughput across four batches
on 200 texts per batch size. Mean cosine fidelity was 0.9426–0.9432 and minima were
0.9069–0.9146. This export failed both fidelity gates, so Phase 6.1 retains Torch.
See [CPU trials](backend/benchmark-phase61-cpu.json), [baseline trace](backend/benchmark-phase61-before.json),
[shedding probe](backend/benchmark-phase61-shed.json), and [ONNX fidelity samples](backend/benchmark-phase61-onnx.json).

### Effects measured during implementation

These C20 probes used separate runs with real embeddings, 200 unique prompts,
and a zero-delay mock provider. They show the direction and magnitude of changes
on this host. The paired comparison below controls for variation between builds.

| Configuration | HTTP mean ms | p95 ms | Requests/s | Semantic completed / shed / timed out |
| --- | ---: | ---: | ---: | ---: |
| Phase 6 baseline | 225.48 | 510.88 | 83.97 | 5 / 0 / 195 |
| Admission shedding and stage budgets | 86.95 | 369.95 | 221.43 | 0 / 197 / 1 |
| Guard and store priority, batching off | 96.69 | 341.45 | 191.26 | 3 / 191 / 6 |

The guard skipped 184 lookups and the writer skipped all 200 missing semantic
vectors in the guard probe. This suppressed background inference under overload.
The unpaired guard probe had a higher mean and a lower p95 than the admission-only
probe. [Guard probe raw data](backend/benchmark-phase61-guard.json)

The real-model short-text capacity run used 200 texts for each concurrency. The
single-call workers and batch workers each used two workers with Torch intra-op
and inter-op set to one. The Phase 6 reference used one worker and nine inter-op
threads. The concurrency-one batch result includes the collection window.

| Configuration | Concurrency | p50 ms | p95 ms | Texts/s |
| --- | ---: | ---: | ---: | ---: |
| Phase 6 | 1 | 14.40 | 22.59 | 64.08 |
| Phase 6 | 5 | 77.86 | 105.17 | 62.08 |
| Phase 6 | 20 | 281.90 | 356.54 | 67.48 |
| CPU-sized workers, single calls | 1 | 12.49 | 19.13 | 72.72 |
| CPU-sized workers, single calls | 5 | 52.68 | 68.89 | 91.65 |
| CPU-sized workers, single calls | 20 | 220.23 | 258.11 | 89.33 |
| CPU-sized workers, micro-batches | 1 | 16.05 | 26.20 | 57.77 |
| CPU-sized workers, micro-batches | 5 | 28.41 | 42.07 | 163.18 |
| CPU-sized workers, micro-batches | 20 | 49.71 | 105.12 | 321.41 |

Raw capacity samples are available for [Phase 6](backend/benchmark-phase61-capacity-baseline.json),
[CPU-sized single calls](backend/benchmark-phase61-capacity-threads.json), and
[CPU-sized batches](backend/benchmark-phase61-capacity-batch.json).

The first paired HTTP session measured +46.76 ms mean C20 overhead. Two of those
trials spent an average of 14–21 ms on cache Redis GETs, and several in-flight
model batches finished hundreds of milliseconds after dispatch. The subsequent
writer change coalesces duplicate cache keys, compresses once per writer batch,
and gives the existing Redis pipeline a group of writes. Admission also sheds
when every worker slot is occupied and the oldest batch is overdue. The follow-up C20 probe measured
74.14 ms mean, 308.39 ms p95, and 8.45 ms mean for the Redis GET. This unpaired probe
had zero client errors. [First paired session](backend/benchmark-phase61-http-first.json)
[Writer probe](backend/benchmark-phase61-writer-probe.json)

### Reproduce Phase 6.1 benchmarks

Use the Topology A development services and the same baked-model container
described above. Archive Phase 5.1 into `/tmp/p51` and the checked-out Phase 6.1
source into `/tmp/p6`. The exact-hit comparison uses the Phase 6 runtime as its
reference. These commands work in bash and PowerShell.

```sh
git archive --format=tar --output=phase6-reference.tar bce34f1 backend
docker cp phase6-reference.tar gateway-cache-bench:/tmp/phase6-reference.tar
docker exec gateway-cache-bench sh -c 'mkdir -p /tmp/p60 && tar -xf /tmp/phase6-reference.tar -C /tmp/p60'
docker exec --workdir /tmp/p6/backend --env TEST_DATABASE_URL=postgresql+asyncpg://gateway:gateway-dev-password@postgres:5432/gateway_test gateway-cache-bench python -m scripts.benchmark_phase6 --phase61 --topology A --baseline /tmp/p51/backend --exact-baseline /tmp/p60/backend --embedder sentence-transformers --output /tmp/phase61-http.json
docker cp gateway-cache-bench:/tmp/phase61-http.json backend/benchmark-phase61-http-local.json
```

Repeat with `--probe --concurrency 1` in place of `--phase61` to capture unloaded
HTTP lookup timings. Use `scripts.benchmark_semantic_capacity` to measure direct
model throughput. On Phase 6.1, set `CACHE_EMBED_BATCH_MAX=1` and
`CACHE_EMBED_BATCH_WINDOW_MS=0` for the CPU-sized single-call comparison.

### Initial Topology A results

The final session measured runtime commit `d8f0e9b`. Each pair used 200 requests,
the stated concurrency, alternating run order and the default timeouts. Table
entries are averages across five trials per build. The difference interval is a
paired Student t interval over the five trial means. Cache-off and exact-only
trials use the fake embedder at startup because those paths make no embedding calls.

| Workload | Reference | Reference mean / p50 / p95 ms | Phase 6.1 mean / p50 / p95 ms | Reference / Phase 6.1 req/s | Mean delta ms and 95% interval |
| --- | --- | ---: | ---: | ---: | --- |
| C5 unique misses | Phase 5.1 | 9.02 / 8.27 / 14.92 | 18.93 / 14.87 / 46.32 | 529.88 / 270.37 | +9.92 [4.26, 15.57] |
| C20 unique misses | Phase 5.1 | 51.12 / 41.16 / 116.00 | 77.28 / 47.34 / 321.71 | 369.24 / 250.27 | +26.16 [18.11, 34.22] |
| C20 cache off | Phase 5.1 | 45.90 / 37.58 / 106.15 | 45.22 / 39.26 / 101.60 | 408.36 / 415.55 | -0.68 [-6.78, 5.41] |
| C20 exact hits | Phase 6 | 52.40 / 44.36 / 117.76 | 50.49 / 42.03 / 113.04 | 359.58 / 375.76 | -1.91 [-10.72, 6.91] |

| Workload | Semantic attempts | Completed | Shed | Timed out |
| --- | ---: | ---: | ---: | ---: |
| C5 unique misses | 1,000 | 8 (0.8%) | 946 (94.6%) | 46 (4.6%) |
| C20 unique misses | 992 | 0 (0%) | 957 (96.5%) | 35 (3.5%) |

Eight C20 cache lookups timed out before entering the semantic stage. Measured C20
semantic lookup time averaged 8.61 ms, including Redis for those requests. The cache
GET itself averaged 8.66 ms across all 1,000 requests. These are overlapping measures.
The end-to-end difference was +26.16 ms, above the 10 ms target. Long in-flight inference
and scheduling stalls remained visible under load. No C20 attempt reached the vector query,
so pgvector execution did not contribute to that workload's overhead.

| Stage | C1 p50 / p95 / max ms | C20 p50 / p95 / max ms |
| --- | ---: | ---: |
| Lookup reaching the semantic stage | 32.37 / 44.76 / 57.15 | 5.69 / 21.90 / 285.96 |
| Embedding stage | 25.03 / 39.13 / 41.83 | 19.71 / 48.77 / 283.22 |
| Executor queue wait | 3.35 / 4.08 / 9.00 | 2.93 / 7.17 / 19.28 |
| Inference worker wall time | 21.46 / 35.49 / 67.20 | 145.78 / 534.97 / 534.97 |
| Vector query including pool acquisition | 5.19 / 17.75 / 32.65 | No samples |

| Lookup duration bin | C1 count | C20 count |
| --- | ---: | ---: |
| =2 ms | 0 | 179 |
| (2, 5] ms | 0 | 279 |
| (5, 10] ms | 0 | 318 |
| (10, 20] ms | 0 | 160 |
| (20, 40] ms | 160 | 16 |
| (40, 75] ms | 40 | 37 |
| (75, 150] ms | 0 | 1 |
| >150 ms | 0 | 2 |

A 10 ms scheduling margin was used to assess the 150 ms deadline. The two
C20 outliers exceeded that margin. The embedding timer itself took up to 283.22 ms
to return during an event-loop scheduling stall. C20 loop lag was 4.13 ms at p95,
with a 278.89 ms maximum. Async deadlines need a runnable event loop to fire.
C20 queue depth peaked at 14 against the 64-job bound. The snapshot recorded six
abandoned jobs cancelled before execute and 29 abandoned jobs finishing in flight,
with about 2.84 worker-seconds counted after caller abandonment.

#### Real model and mock provider delay

Each mode used 200 requests at concurrency 20. The workload was 100 exact repeats,
50 paraphrase requests drawn from 20 hand-built pairs, and 50 unique prompts.
Cache entries were seeded at zero mock delay before measuring. Shed percentages
use requests that entered the semantic stage as the denominator. Prices are the
mock model's USD 1 per million input tokens and USD 2 per million output tokens.

| Mock delay | Mode | Mean / p50 / p95 ms | Req/s | Exact / semantic hits | Shed | USD saved |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 500 ms | Off | 521.33 / 509.14 / 602.15 | 37.76 | 0 / 0 | — | 0 |
| 500 ms | Exact | 268.60 / 276.58 / 539.51 | 73.04 | 100 / 0 | — | 0.00250000 |
| 500 ms | Semantic | 284.40 / 297.98 / 582.73 | 68.57 | 100 / 0 | 86.0% | 0.00250000 |
| 1,500 ms | Off | 1,516.72 / 1,507.30 / 1,566.64 | 13.14 | 0 / 0 | — | 0 |
| 1,500 ms | Exact | 771.35 / 789.28 / 1,559.17 | 25.72 | 100 / 0 | — | 0.00250000 |
| 1,500 ms | Semantic | 814.99 / 915.05 / 1,836.72 | 24.24 | 100 / 0 | 85.71% | 0.00250000 |

All 9,200 timed requests in the paired and mixed workloads returned successfully.
The mixed workloads show the benefit of exact hits. Semantic mode added no hits in
these small workloads at the unchanged threshold, with shedding on most eligible
lookups. These results apply to the measured workload and host. [Paired and mixed
raw samples](backend/benchmark-phase61-http.json) and [C1 raw samples](backend/benchmark-phase61-c1.json)

### Deadline follow-up on Topology A

The follow-up used runtime commit `a4318f1`, Docker Desktop 4.77.0, and WSL2 kernel
6.6.87.2. The Intel Core Ultra 5 125H host exposed all 18 logical CPUs to Docker.
The container had `cpu.max = max 100000`, the effective cpuset `0-17`, and no cgroup
memory limit. The Docker guest had 7.47 GiB total memory. MiniLM used Torch with one
intra-op and one inter-op thread and two embedding workers. Both worker threads
reported `(1, 1)` before and after a forward pass.

Each row below covers five alternating pairs of 200 requests per build. The last
column is the paired mean difference and its 95% Student t interval.

| Workload | Reference | Reference mean / p50 / p95 ms | Follow-up mean / p50 / p95 ms | Reference / follow-up req/s | Mean delta ms and 95% interval |
| --- | --- | ---: | ---: | ---: | --- |
| C5 unique misses | Phase 5.1 | 17.77 / 16.56 / 26.93 | 29.02 / 23.57 / 52.77 | 300.36 / 174.99 | +11.24 [-2.99, 25.48] |
| C20 unique misses | Phase 5.1 | 61.18 / 51.50 / 130.25 | 105.37 / 70.14 / 382.52 | 318.16 / 193.36 | +44.18 [8.36, 80.00] |
| C20 cache off | Phase 5.1 | 49.62 / 42.99 / 109.11 | 48.92 / 41.06 / 110.95 | 379.57 / 387.69 | -0.70 [-8.28, 6.87] |
| C20 exact hits | Phase 6 | 47.93 / 40.51 / 100.20 | 50.52 / 42.86 / 108.91 | 395.44 / 375.45 | +2.60 [-5.51, 10.71] |

| Unique misses | Semantic attempts | Completed | Shed | Timed out |
| --- | ---: | ---: | ---: | ---: |
| C1 | 200 | 194 (97.0%) | 0 (0%) | 6 (3.0%) |
| C5 | 1,000 | 2 (0.2%) | 957 (95.7%) | 41 (4.1%) |
| C20 | 990 | 0 (0%) | 946 (95.6%) | 44 (4.4%) |

Ten C20 lookups timed out before reaching the semantic stage. The semantic-stage
lookup timer, which includes the preceding exact Redis GET for attempts that reached
the stage, averaged 9.24 ms. The GET averaged 10.73 ms across all 1,000 requests.
The pre-provider accounting Redis command rose from 4.05 to 26.46 ms mean, and total
API process CPU rose from 2.52 to 6.25 ms per request. These timings overlap other
work. One vector call started, ran for 37.58 ms including pool acquisition, and timed
out. Inference and scheduling contention were visible across the rest of the
request path. The C20 mean exceeded the 10 ms overhead target.

| Stage | C1 p50 / p95 / max ms | C20 p50 / p95 / max ms |
| --- | ---: | ---: |
| Lookup reaching the semantic stage | 30.97 / 42.67 / 47.66 | 5.85 / 33.42 / 305.41 |
| Embedding stage | 23.68 / 35.64 / 40.95 | 40.79 / 43.70 / 303.58 |
| Executor queue wait | 3.28 / 4.08 / 10.60 | 2.48 / 24.38 / 24.41 |
| Inference worker wall time | 20.29 / 31.63 / 52.81 | 161.88 / 735.69 / 735.69 |
| Vector query including pool acquisition | 5.28 / 12.90 / 26.12 | 37.58 / 37.58 / 37.58 (one sample) |

| Lookup duration bin | C1 count | C20 count |
| --- | ---: | ---: |
| =2 ms | 0 | 166 |
| (2, 5] ms | 0 | 279 |
| (5, 10] ms | 0 | 257 |
| (10, 20] ms | 0 | 207 |
| (20, 40] ms | 176 | 37 |
| (40, 75] ms | 24 | 42 |
| (75, 150] ms | 0 | 1 |
| >150 ms | 0 | 1 |

The C20 outlier exceeded the 10 ms scheduling margin. The C20 loop-lag p95 was
7.55 ms, with a 386.76 ms maximum. The queue peaked at 14 of 64 pending jobs.
Seven abandoned jobs were dropped before inference and 36 finished in flight,
accounting for 3.44 worker-seconds after caller abandonment.

| Mock delay | Mode | Mean / p50 / p95 ms | Req/s | Exact / semantic hits | Shed | USD saved |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 500 ms | Off | 519.38 / 513.64 / 554.00 | 37.97 | 0 / 0 | — | 0 |
| 500 ms | Exact | 273.46 / 291.88 / 545.66 | 71.35 | 100 / 0 | — | 0.00250000 |
| 500 ms | Semantic | 319.86 / 492.38 / 939.13 | 60.86 | 100 / 0 | 87.0% | 0.00250000 |
| 1,500 ms | Off | 1,518.84 / 1,515.80 / 1,538.69 | 13.14 | 0 / 0 | — | 0 |
| 1,500 ms | Exact | 771.74 / 787.18 / 1,545.80 | 25.71 | 100 / 0 | — | 0.00250000 |
| 1,500 ms | Semantic | 840.39 / 1,508.49 / 1,951.51 | 20.67 | 97 / 0 | 84.5% | 0.00242500 |

Each mixed run had 200 C20 requests, including 50 paraphrases drawn from 20 hand-built
pairs. Use the results for the observed latency and cost on this workload. The small
sample and heavy shedding preclude estimating a broader semantic hit rate. All 9,400
requests in the paired, mixed, and C1 follow-up trials returned HTTP 200.
[Paired and mixed raw samples](backend/benchmark-phase61-deadline-http.json) ·
[C1 raw samples](backend/benchmark-phase61-deadline-c1.json)

Separate C20 controls measured 233.46 ms mean with the standard Torch batch limit
and 223.71 ms with single calls. The fake-embedder control returned 60 accounting
Redis-related 503s before cache lookup. These probes used 200 requests each,
with no alternating reference trials. The results give no basis for attributing the
host's latency variation to Torch alone. [Diagnostic raw samples](backend/benchmark-phase61-diagnostic-controls.json)

An experimental admission estimate scaled its EWMA by the number of texts in each
batch. In five alternating pairs of C20 requests with semantic caching enabled in
both builds, peak queue depth fell from 18 to 3 and timed-out lookups fell from 56 to
29 per 1,000 requests. HTTP mean moved from 89.90 to 86.83 ms and p95 from 340.43 to
346.02 ms. The paired delta was -3.06 ms with a 95% interval of [-21.32, 15.19]. The
candidate had three lookups beyond the scheduling margin, compared with zero in its
reference runs. Phase 6.1 keeps the existing admission estimate.
[Batch-cost experiment raw samples](backend/benchmark-phase61-batch-cost-paired.json)

For this measured host and C20 traffic, exact-only is the recommended production mode.
For semantic deployments, start at one Torch intra-op and inter-op thread per process.
Use one embedding worker on a two-core container, and test up to two once the API has
at least one core of capacity left after inference. Size across the whole container
when running multiple API processes. Qualify capacity at the expected concurrency
with the production prompt lengths, and use the stage histograms, shed rates, and
deadline overruns to decide whether a deployment has enough headroom.

### Model startup and the long C20 stall

A CPython GC callback recorded a generation-2 collection lasting **317.67 ms**
during a 200-request C20 cold-miss burst. Peak loop lag was 316.06 ms and the
longest lookup took 325.01 ms. A timer scheduled for 40 or 150 ms could only
resume after that pause. The real-model loader now performs one full collection
after warmup, before readiness. In the next diagnostic burst, the longest GC
pause was 1.25 ms, peak loop lag was 16.67 ms and the longest lookup took
72.49 ms. HTTP mean fell from 89.15 to 68.96 ms in these unpaired probes.
This incurs startup work once per model load. Automatic GC remains enabled for
the lifetime of the process. Set `P61_TRACE_GC=1` on the benchmark driver to
record GC generation and duration alongside request and stage timings.
[Before collection](backend/benchmark-phase61-gc-before.json.gz) ·
[After collection](backend/benchmark-phase61-gc-warm.json.gz)

A separate five-pair C20 control with serial tokenization and the original GC
behavior measured +24.51 ms versus Phase 5.1 (95% interval -16.87 to +65.90).
It still had a lookup longer than 290 ms. The deployed tokenizer settings retain
their model defaults. [Tokenizer control](backend/benchmark-phase61-tokenizer-control.json.gz)

### Final Topology A qualification

The final HTTP session used revision `0dbc3e5`, the same 18-logical-CPU Docker
guest, two Torch workers, one intra-op and one inter-op thread, and the default
deadlines. PostgreSQL ran in a fresh pgvector container on the Compose network.
Each comparison used five alternating pairs of 200 requests per build.
Latency columns give the average of each build's trial mean, median and p95.
The last column uses a paired Student t interval on the five trial means.

| Workload | Reference mean / p50 / p95 ms | Final mean / p50 / p95 ms | Reference / final req/s | Mean difference ms (95% interval) |
| --- | ---: | ---: | ---: | ---: |
| C5 misses vs Phase 5.1 | 10.54 / 9.12 / 17.18 | 16.34 / 13.40 / 38.74 | 476.44 / 306.88 | +5.80 [-0.49, 12.08] |
| C20 misses vs Phase 5.1 | 52.81 / 43.74 / 117.59 | 53.14 / 46.16 / 101.67 | 357.88 / 355.06 | +0.33 [-6.62, 7.28] |
| C20 cache off vs Phase 5.1 | 52.17 / 44.71 / 121.59 | 52.35 / 43.11 / 127.50 | 357.98 / 357.36 | +0.18 [-10.60, 10.97] |
| C20 exact hits vs Phase 6 | 63.43 / 51.17 / 147.79 | 57.92 / 48.46 / 125.82 | 295.87 / 330.66 | -5.50 [-22.11, 11.10] |

At C5, 6 of 1,000 semantic lookups completed, 951 were shed and 43 timed out.
At C20, 0 of 1,000 completed, 954 were shed and 46 timed out. The modest C5
overhead came mainly from shedding, contrary to the expectation that most C5
lookups would complete. All 1,000 exact requests hit Redis on each build.

The C20 queue peaked at 13 of 64 jobs. Three abandoned jobs were removed before
inference, and 41 jobs already running when abandoned consumed 1.33 worker-seconds
after abandonment. The mean C20 lookup took 7.98 ms, including the exact Redis
GET (6.02 ms mean). The accounting Redis command averaged 10.43 ms against
4.94 ms in the reference. These concurrent and overlapping stage measurements
should not be added to the end-to-end paired difference.
[Final HTTP samples](backend/benchmark-phase61-final-http.json.gz)

Each mixed run used 200 requests at C20, with 100 exact repeats, 50 paraphrases
from 20 hand-built pairs and 50 unique prompts. Entries were seeded at zero delay.
Shed percentages use semantic attempts as their denominator. Costs use the mock
model's rates of $1 per million input tokens and $2 per million output tokens.

| Mock delay | Mode | Mean / p50 / p95 ms | Req/s | Exact / semantic hits | Shed | USD saved |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 500 ms | Off | 520.41 / 509.39 / 581.28 | 37.71 | 0 / 0 | — | 0 |
| 500 ms | Exact | 274.07 / 322.44 / 549.32 | 70.37 | 100 / 0 | — | 0.002500 |
| 500 ms | Semantic | 280.33 / 303.51 / 570.79 | 69.66 | 100 / 0 | 95% | 0.002500 |
| 1,500 ms | Off | 1,521.56 / 1,510.54 / 1,561.99 | 13.06 | 0 / 0 | — | 0 |
| 1,500 ms | Exact | 777.26 / 817.83 / 1,555.93 | 25.39 | 100 / 0 | — | 0.002500 |
| 1,500 ms | Semantic | 788.01 / 794.10 / 1,595.14 | 25.07 | 100 / 0 | 80% | 0.002500 |

Exact hits accounted for all observed savings. These data support using exact-only
caching for this host and workload. The narrow paraphrase corpus, unchanged match
threshold and heavy shedding limit any inference about production semantic hit rates.

| Stage | C1 p50 / p95 / max ms | C20 p50 / p95 / max ms |
| --- | ---: | ---: |
| Lookup including exact GET | 30.21 / 41.66 / 53.92 | 5.14 / 21.79 / 68.62 |
| Admission, queue and embedding | 24.53 / 40.00 / 41.62 | 39.94 / 46.40 / 57.33 |
| Queue wait for jobs that started | 3.31 / 4.15 / 6.78 | 3.09 / 32.60 / 32.64 |
| Worker inference, including abandoned work | 20.92 / 38.72 / 101.70 | 99.79 / 162.36 / 169.29 |
| Vector query including pool acquisition | 4.70 / 14.31 / 21.29 | 36.01 / 36.01 / 36.01 (one call) |

| Lookup duration | =2 ms | (2, 5] | (5, 10] | (10, 20] | (20, 40] | (40, 75] | (75, 150] | >150 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| C1, 200 requests | 26 | 0 | 0 | 0 | 153 | 21 | 0 | 0 |
| C20, 1,000 requests | 120 | 369 | 277 | 182 | 7 | 45 | 0 | 0 |

At C1, 162 of 200 lookups completed, 26 were shed and 12 timed out.
The maximum across all 2,400 measured semantic-eligible misses (C1, C5,
C20 and mixed) was **73.09 ms**, within the 150 ms overall deadline and
10 ms scheduling margin. All 9,400 timed HTTP requests succeeded.
This measures the tested bursts. OS starvation or a later GC pause can still
delay a fallback. [Unloaded C1 samples](backend/benchmark-phase61-final-c1.json.gz)

#### Paired real-embedder capacity

Each cell reports p50 ms / p95 ms / texts per second. Five trials per
configuration used 200 short texts at each concurrency, alternating configuration
order between trials. These direct calls measure model capacity without admission
shedding. C1 mean service latency, including dispatch, was 15.90 ms for Phase 6,
14.76 ms for CPU-sized single calls and 18.63 ms with the batch window enabled.

| Configuration | C1 | C5 | C20 |
| --- | ---: | ---: | ---: |
| Phase 6, one worker | 14.28 / 26.74 / 63.08 | 72.56 / 105.49 / 65.75 | 322.16 / 403.04 / 62.56 |
| Two CPU-sized workers, single calls | 13.43 / 24.21 / 67.64 | 59.33 / 85.66 / 81.12 | 245.66 / 293.25 / 80.18 |
| Two workers, batches up to eight | 17.43 / 29.07 / 53.79 | 31.76 / 46.37 / 151.23 | 56.00 / 98.72 / 319.54 |

At C20 the CPU-sized single calls gained 17.62 texts/s [5.94, 29.29] against
Phase 6. Batching added 239.36 texts/s [158.53, 320.20] against single calls.
At C1 the batch window added 4.00 ms to median latency. To repeat the comparison
in the baked-model container, use the Phase 6 reference backend directory:

```sh
python -m scripts.benchmark_semantic_capacity --baseline /tmp/p60/backend --output /tmp/capacity-paired.json
```

[All 9,000 individual embedding timings](backend/benchmark-phase61-capacity-paired.json)

## Phase 7B implementation progress

Generation snapshots are immutable and captured once after authentication/model
resolution, before admission can wait for rate limits or budgets. The same
snapshot follows the request through the asynchronous writer. An in-flight request
that finishes after a bump writes into its old namespace, so it cannot repopulate
the new generation. Missing scopes default to zero after a successful startup load.

```mermaid
flowchart LR
    P[Postgres generations and atomic audit] --> R[Background refresh]
    P --> N[Publish after commit]
    N --> M[Process generation map]
    R --> M
    M --> S[Immutable request snapshot]
    S --> A[Existing admission limits and budgets]
    A --> K[v2 exact key and semantic filters]
    S --> W[Store using original snapshot]
```

Exact keys use `cache:v2:<tenant UUID>:<SHA256>`; the hash covers the existing
request identity plus global, tenant, model and tag generations, normalized tags
and the model cache version. Semantic queries filter the same values explicitly.
Default generation-zero, untagged, version-1 context fingerprints retain legacy
compatibility. Other contexts include the new metadata. No request-path generation
reads use Redis or Postgres; exact hits still issue one cache GET.

Model generation scopes use the resolved registry alias, including when traffic
uses an explicit `provider/upstream` name. Request keys retain the original model
spelling, preserving the existing separation between those requests. Request
invalidation resolves the model the same way as normal traffic. Cleanup maps known
upstream spellings to their registry aliases. The in-process map requires memory
proportional to the number of invalidated scopes. Restart/redeploy all instances
after changing `models.yaml` or freshness data; these files load at startup.

A bump commits its audit and generation together, updates the local map before
returning, then publishes. Updates merge monotonically, including late refreshes
and out-of-order notifications. Other instances see updates after pub/sub delivery
or within `CACHE_GENERATION_REFRESH_SECONDS` (default 5 seconds). If refresh fails
and the last successful snapshot expires, caching is skipped until refresh succeeds;
provider traffic remains fail-open. Cleanup removes stale generation rows in bounded
batches under `CACHE_CLEANUP_TIMEOUT_SECONDS` (default 1).

`X-Gateway-Cache-Tags: product-docs,pricing-v2` groups entries by data source.
Tags are tenant-local, normalized to lowercase, deduplicated and sorted. Up to five
comma-separated tags are accepted, each 1 to 64 characters in `[A-Za-z0-9._:-]`.
Invalid input is ignored with `X-Gateway-Cache-Warning: invalid_cache_tags` and a
process counter. Different tag sets never match. Bumping one source tag invalidates
entries containing that tag without affecting other tenants.

Local Ruff, formatting and strict mypy pass. The last complete local suite passed
1,133 tests with five manual skips and 99.9827% coverage. The final pre-admission
snapshot correction passed the focused generation, invalidation and streaming checks;
its complete local rerun was interrupted to expedite after a test-only timing miss.
That streaming conformance test passes with its dedicated I/O fixture. The final hosted matrix passes Python 3.11/3.12/3.13 and Compose, with 1,135 tests
per runtime. Final-build paired timing is measured; performance acceptance is not established.
The [qualification report](backend/eval/reports/phase7b/phase7b.md) records each
acceptance criterion, confidence intervals and limitations. The final paired session
(`2026-12-11T16:42:29.646779+00:00` to `2026-12-11T16:45:02.986503+00:00`)
compares Git archives of `0938cb5` and Phase 7A `040360b`: Topology A, default
timeouts, 200 requests at C20, five alternating pairs per workload. All 30 trials
are valid (6,000 requests; zero client errors).
[Final paired raw JSON](backend/eval/reports/phase7b/benchmark-final.json) includes
individual observations. Latest source CI: https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/48799495163.
The 600 propagation trials, bulk, mixed-workload and held-out results below retain
[original evidence](backend/eval/reports/phase7b/benchmark.json) from `6b3a0d4`;
this paired-only rerun does not remeasure them.

| Workload | Paired mean overhead ms | 95% interval ms |
| --- | ---: | --- |
| Exact miss | +2.21 | [-13.35, 17.78] |
| Exact hit | +13.70 | [-25.42, 52.82] |
| Cache off | +7.49 | [0.80, 14.17] |

Both builds use one cache GET on eligible requests (zero when off), with identical
request-attributed Redis command counts (3 enabled, 2 off). Hits issue no cache writes.
Differences are current minus baseline; 95% Student-t intervals use five paired
trial means (df=4). Hit and cache-off point estimates exceed a few milliseconds;
intervals are wide, and cache-off excludes zero in this session. No trials or
outliers were discarded. Classifier p50/p95 is 11.43/22.80 us
over 2,100 short train/dev prompts. Propagation p50/p95/max (including HTTP miss
probe and generation confirmation) is 6.14/10.92/19.13 ms on the same instance,
6.04/11.24/27.69 ms through pub/sub, and 2263.88/2291.26/2306.53 ms with pub/sub
disabled, below the default five-second bound. Local generation application
finishes before invalidation returns. The same-instance propagation figure is
neither invalidation-call duration nor a stale-serving window: its timer starts
after response receipt and includes a subsequent miss probe plus a separate
generation-confirmation HTTP round trip. New requests starting on that instance
after a generation-bump response have a zero-ms logical stale-serving window.
Already-in-flight requests may finish using their old captured vector; their
stores remain in the old namespace. Request-scope deletion has its separately
documented race limitation. The bulk bump figures measure call duration instead.

At 100,000 matching Postgres/Redis entries, generation bumps average 19.77 ms
(16.16 ms before seeding); physical Postgres deletion takes 4.30 seconds in ten
10,000-row batches. Post-bump lookup probes do not degrade in this sample; those
single pre/post trials are not a confidence-qualified paired degradation test.
The mixed workload's off/standard/strict hit rates are 75%/62.5%/50%, with
0/25/50 skipped requests out of 200. Standard and strict avoid all 25 repeated
volatile cache hits observed with freshness off.

| Configuration | Default | Meaning |
| --- | ---: | --- |
| `CACHE_GENERATION_REFRESH_SECONDS` | 5 | Maximum snapshot age; refresh starts every half-period |
| `CACHE_GENERATION_PUBSUB` | true | Enable immediate cross-instance generation updates |
| `CACHE_DEFAULT_TTL_SECONDS` | 86400 | Stable TTL when the tenant has no override |
| `CACHE_SEMI_VOLATILE_TTL_SECONDS` | 3600 | Semi-volatile TTL ceiling |
| `CACHE_MAX_TTL_SECONDS` | 31536000 | Global hard TTL ceiling |
| `CACHE_FRESHNESS_YEAR_WINDOW` | 1 | Distance from current UTC year treated as recent |
| `CACHE_INVALIDATION_RPM` | 10 | Tenant control endpoint requests/minute/key |
| `CACHE_CLEANUP_TIMEOUT_SECONDS` | 1 | Background cleanup and purge statement bound |

### Phase 7B invalidation API

`POST /admin/cache/invalidate` uses `ADMIN_TOKEN`. Its JSON body has `tenant_id`
(required except for global), `scope`, `reason` (optional, at most 200 characters),
and the scope's target: `model`, `tag`, or `request` (a chat completion payload).
`scope_user_id` optionally supplies the request's user scope. Send the original
`X-Gateway-Cache-Tags` header for request deletion. Generation scopes are `global`,
`tenant`, `model`, and `tag`; `request` physically deletes current exact keys and
matching semantic rows. The response contains `new_generation`, `entries_removed`
(best effort, nullable), and `audit_id`. Generation bumps perform no key scans.
Request deletion can race with an in-flight store; use a generation bump when the
old response must remain unreachable despite concurrent work.

`POST /v1/cache/invalidate` uses a tenant API key and the same body without
`tenant_id`. It forbids global scope and strictly uses the authenticated tenant.
`allow_self_service_invalidation=false` disables it. A dedicated bucket uses the
existing Redis limiter, default `CACHE_INVALIDATION_RPM=10` requests/minute/key.
This endpoint adds one limiter Redis call; chat requests do not. If the limiter is
unavailable, the endpoint returns 503 without invalidating. Rejected attempts are
logged with actor, tenant, request id and rejection code, without payload contents.
Successful calls persist an audit row; request targets contain only a SHA256 hash.

`GET /admin/cache/generations?tenant_id=...` includes that tenant's scopes and
global scopes. `GET /admin/cache/invalidations` accepts `tenant_id`, `scope`,
`actor_type`, `from`, `to`, `limit` (1 to 1000), and `offset`. Both require admin
auth. `POST /admin/cache/purge` accepts `tenant_id`, timezone-aware `older_than`,
optional `model`, and `limit` (1 to 10000, default 1000); it returns
`entries_removed` and `remaining`. Purge reclaims Postgres space only, with bounded
batch size and statement timeout; correctness never depends on it.

Bash:

```bash
curl -X POST "$BASE/admin/cache/invalidate" -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  -d "{\"tenant_id\":\"$TENANT_ID\",\"scope\":\"tag\",\"tag\":\"product-docs\",\"reason\":\"source updated\"}"
curl -X POST "$BASE/v1/cache/invalidate" -H "Authorization: Bearer $TENANT_KEY" \
  -H 'Content-Type: application/json' -d '{"scope":"tenant","reason":"source updated"}'
```

PowerShell:

```powershell
$body = @{tenant_id=$env:TENANT_ID; scope='tag'; tag='product-docs'; reason='source updated'} | ConvertTo-Json
Invoke-RestMethod "$env:BASE/admin/cache/invalidate" -Method Post `
  -Headers @{Authorization="Bearer $env:ADMIN_TOKEN"} -ContentType 'application/json' -Body $body
$body = @{scope='tenant'; reason='source updated'} | ConvertTo-Json
Invoke-RestMethod "$env:BASE/v1/cache/invalidate" -Method Post `
  -Headers @{Authorization="Bearer $env:TENANT_KEY"} -ContentType 'application/json' -Body $body
```

### Phase 7B freshness and TTL policy

The startup-loaded English rules in `app/services/data/freshness_v1.json` classify
the request before either cache lookup or storage. The version is persisted with
every entry. Code spans and contextual homonyms (electrical current, SQL's latest
row) are excluded from temporal cues. Live-data words and explicit now/today cues
are volatile; current/latest/recent and relative periods are semi-volatile. Nearby
years within `CACHE_FRESHNESS_YEAR_WINDOW=1` of the UTC year are semi-volatile,
except explicit historical, fictional, code or dataset contexts.

| Tenant policy | Volatile | Semi-volatile | Stable |
| --- | --- | --- | --- |
| `standard` (default) | Skip lookup/store | TTL at most 3600s | Tenant/default TTL |
| `strict` | Skip lookup/store | Skip lookup/store | Tenant/default TTL |
| `off` (unsafe) | Tenant/default TTL | Tenant/default TTL | Tenant/default TTL |

Stable TTL starts from tenant `ttl` or `CACHE_DEFAULT_TTL_SECONDS` (86400).
`CACHE_SEMI_VOLATILE_TTL_SECONDS` defaults to 3600. Optional model
`cache_ttl_seconds`, tenant `cache_max_ttl_seconds` and global
`CACHE_MAX_TTL_SECONDS` (31536000) cap the result. Each stored TTL receives uniform
±10% jitter, rounded down to an integer, with a one-second minimum. Hard ceilings
apply after jitter, so jitter is clipped at those ceilings. The request header
`X-Gateway-Cache-TTL` is another hard ceiling and only shortens TTL; invalid or
non-positive values are ignored. Lookup also enforces the incoming request's TTL
against entry age, so a shorter header cannot serve an older cached response.

Incoming requests are classified using the current lexicon even when an old entry
exists. Redis values and semantic rows store freshness class, lexicon version and
TTL used. `request_logs.cache_skip_reason` records `freshness_volatile` or
`freshness_strict`. `/admin/cache/freshness/stats` and `/admin/cache/stats` include
process-local counts by class/policy, skipped fractions and classifier timings.
Counterfactual hit-rate impact is null in online stats: skipped prompts do not
perform Redis probes. The paired mixed benchmark measures that impact separately.

`backend/eval/freshness_prompts.jsonl` contains 300 original deterministic synthetic
prompts in 20 template groups, including 100 code/homonym/history cases. Splits by
group contain 150 train, 60 dev and 90 held-out prompts (50/20/30 percent). The
tuning loader refuses the held-out split. The train/dev classifier checks pass;
the frozen held-out split was evaluated once with the following results. Wilson
intervals treat prompts as samples; shared templates make the observations
correlated, so the intervals do not establish production accuracy.

| Held-out metric | Count / n | Rate | Wilson 95% interval |
| --- | ---: | ---: | --- |
| Volatile recall | 30 / 30 | 100% | 88.65% to 100% |
| Semi-volatile recall | 30 / 30 | 100% | 88.65% to 100% |
| Stable false-skip rate | 0 / 30 | 0% | 0% to 11.35% |

The 95% volatile recall point target is met; the small sample does not establish
that its population lower bound exceeds 95%. Original selection and predictions
are in [the Phase 7B evidence directory](backend/eval/reports/phase7b/). The
newline identity mapping there verifies the original Windows CRLF dataset against
Git's LF checkout without changing prompts, rules, labels or predictions. Future
selection hashes normalize UTF-8 text newlines. The held-out split was not rerun.
Regenerate and check in
either bash or PowerShell:

```sh
uv run --directory backend --frozen python scripts/generate_freshness_prompts.py
uv run --directory backend --frozen pytest tests/test_freshness.py --no-cov
```

Limitations: English-oriented heuristics favor skipping volatile prompts, including
some educational prompts with live-data words. Classification examines requests
only; an answer can introduce time-sensitive facts absent from the prompt.
`off` permits stale data. Generation `entries_removed` is null because old entries
are unreachable without scanning; request deletion counts are best effort.

Deferred to later phases: routing (8), evaluation engine and cascading (9),
observability (10), dashboard (11), and system benchmarking (12). Semantic match
quality remains closed at Phase 7A. Stale-while-revalidate, refresh-ahead, warming,
webhooks, invalidation UI, PII scrubbing and multilingual freshness are out of scope.

### Phase 7B benchmark reproduction

Run these commands from the repository root in either bash or PowerShell. Both
builds, the HTTP generator and intermediate output use the container's native Linux
filesystem (Topology A). The benchmark keeps request/Redis/lookup/DB timeouts at
their defaults. Bulk seeding uses batches of 1000 matching Redis/Postgres entries;
cleanup's interval is 86400 seconds during benchmarks so it cannot change the
inventory during measurement. Responses and vectors are synthetic. No real provider
charges or semantic quality measurements are involved. Do not run tests or another
load generator alongside these commands.

```sh
docker compose up --detach --wait postgres redis redis-cache
docker compose --profile test build tests
git archive --format=tar --output=backend/phase7a-baseline.tar 040360b backend
docker compose run --detach --no-deps --name llm-gateway-7b-bench --entrypoint sleep tests infinity
docker exec llm-gateway-7b-bench mkdir -p /tmp/current /tmp/previous
docker cp backend/app llm-gateway-7b-bench:/tmp/current/
docker cp backend/scripts llm-gateway-7b-bench:/tmp/current/
docker cp backend/eval llm-gateway-7b-bench:/tmp/current/
docker cp backend/models.yaml llm-gateway-7b-bench:/tmp/current/
docker cp backend/phase7a-baseline.tar llm-gateway-7b-bench:/tmp/previous.tar
docker exec llm-gateway-7b-bench tar xf /tmp/previous.tar -C /tmp/previous
docker exec -w /tmp/current llm-gateway-7b-bench /app/.venv/bin/python scripts/benchmark_phase7b.py --baseline /tmp/previous/backend --part all --output /tmp/phase7b-raw.json
docker cp llm-gateway-7b-bench:/tmp/phase7b-raw.json backend/eval/reports/phase7b/reproduction.json
docker rm --force llm-gateway-7b-bench
```

`--part paired|propagation|bulk|mixed` selects one stage; paired latency uses 200
requests at C20 in five alternating pairs per case. Startup warm-up verifies rate
accounting before measuring; any failures during a measured trial remain visible
and invalidate that trial. Redis command counts separate request-attributed commands
from asynchronous cache writes. Propagation samples include an HTTP miss probe and
a separate in-process generation confirmation, so reported delays conservatively
include both HTTP round trips. The TTL fallback scenario keeps the default
five-second refresh bound and runs 200 trials, taking several minutes.

The committed held-out output is final. Reproduce train/dev checks and validate the
saved identity mapping; do not rescore the same held-out split to tune rules.
`python -m app.eval.freshness_finalize --freeze <new-file>` creates a new immutable
train/dev selection; `--selection <file> --output <new-file>` reserves its held-out
output before evaluating and refuses an existing output path.

Migration `0008` adds durable cache generations, invalidation audit records, entry
freshness metadata, and tenant freshness/self-service controls. Existing semantic
rows receive generation zero, empty tags, and cache version `1`. Model aliases
accept `cache_version` (default `"1"`) and optional `cache_ttl_seconds`. Bump
`cache_version` whenever an alias is pointed at a different upstream model or its
behavior changes. Tenant cache PATCH accepts `freshness_policy` (`standard`,
`strict`, or unsafe `off`), nullable `cache_max_ttl_seconds` (1 to 31536000), and
`allow_self_service_invalidation` (default true). Settings use the existing auth
context eviction and cross-instance auth invalidation mechanism.

Migration and validation commands work in bash and PowerShell:

```sh
uv run --directory backend --frozen alembic upgrade head
uv run --directory backend --frozen alembic downgrade 0007
uv run --directory backend --frozen alembic upgrade head
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests scripts ../examples
uv run --directory backend --frozen pytest
```
