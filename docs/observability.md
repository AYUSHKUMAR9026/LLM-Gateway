# Observability (Phase 10)

## Redis carry-over

The Phase 9 final 10% trial reported 37 Redis errors and five blocked escalations.
Those errors were not classified at the time; their individual exception types
cannot be recovered retrospectively. Do not relabel them as proven timeouts.

The live Redis inspected on 2026-12-13 retained an EVALSHA SLOWLOG entry lasting
33,411 microseconds, longer than the unchanged 25 ms command timeout. At inspection,
`aof_delayed_fsync=0`, `latest_fork_usec=999`, rewrite inactive and last rewrite
successful. `/data` is the named Docker volume `llm-gateway_redis_data` on native
Linux storage, not the OneDrive workspace. These observations demonstrate a
server-side stall but do not prove fsync caused it. Old SLOWLOG entries contain
command arguments: export only command name, duration and timestamp.

Two application behaviors amplified infrastructure failures: top-up used an
asyncio deadline that included loop scheduling, unlike batched admission; and
both fail-open and fail-closed collapsed infrastructure failures into an
escalation block. Top-up now uses the existing I/O worker with its transport
deadline, and follows `REDIS_FAIL_OPEN`. Fail-open returns
`X-Gateway-Cascade: escalated_unreserved`, records that outcome and the Redis
skip reason in the durable request/cascade rows, and counts skipped accounting.
The original reservation estimate is unchanged; settlement uses actual total
usage, including escalations. Existing DB-led reconciliation repairs budget
totals. Initial unreserved admissions follow the same fail mode. Genuine rate,
hard-budget and expired-reservation refusals remain blocks. Fail-closed serves
the already completed cheaper answer with `escalation_blocked`.

Infrastructure errors are now classified as timeout, connection, script or other;
guard skips are counted separately. A 25 ms timeout cannot distinguish a server
stall, transport stall or client scheduling delay by itself. The local guard
skips calls after consecutive errors under fail-open; successful calls reset the
error streak. No default timeouts were increased.

Counters Redis uses AOF `appendfsync everysec`, explicit 100%/64 MB rewrite
thresholds and `no-appendfsync-on-rewrite yes`. The latter avoids competing fsync
work during rewrites but permits a larger loss window during a crash (potentially
the rewrite duration, not just one second). PostgreSQL usage logs remain the
durable source for budget repair; unlogged in-flight usage can still be lost.
Cache Redis remains non-persistent. Never put counters storage on a Windows bind
mount or assume AOF everysec provides synchronous durability.

### Reproducing the evidence

Run from the repository root in either bash or PowerShell:

```sh
docker compose up -d postgres redis redis-cache
uv run --directory backend --frozen python scripts/redis_evidence.py --output eval/reports/observability/redis-before.json
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests scripts ../examples
docker compose build --build-arg WITH_SEMANTIC=false tests
docker compose run --rm -T tests
```

The capture strips SLOWLOG arguments and client identities. Latency history runs
for five seconds; exit 143 or 124 records the intentional timeout. The JSON also
records exact persistence configuration and the mount location. Capture before
and after a benchmark and do not infer causality from a quiet post-run snapshot.
The current `redis-before.json` was captured after recreating the stopped Redis
service, so its SLOWLOG cannot corroborate the earlier 33,411 microsecond entry.
Its `aof_delayed_fsync=0`, no rewrite and `latest_fork_usec=0` describe that new
process only. Historical errors remain unclassified; new failures are classified
at their exception boundary.

## Exposure, security and workers

`METRICS_ENABLED=true` by default. Disabled mode bypasses HTTP measurement,
creates no Prometheus families and starts no probe or sampling tasks. Existing
instrumentation hooks still perform a context lookup; disabled mode does not
literally execute zero CPU instructions. Benchmark both modes.

`METRICS_MODE=separate_port` starts a dedicated ASGI listener on
`METRICS_PORT=9100`. Exposition rendering runs in a worker thread. Compose
exposes that port only inside its network. Restrict it to scrapers: this listener
has no authentication and reveals operational metadata. `METRICS_MODE=route`
serves `/metrics` on the main port and requires `Authorization: Bearer
<METRICS_TOKEN>`, compared in constant time. Missing configuration denies access.
HTTP request metrics exclude scrapes.

Compose pins both the API listener and scrape target to internal port 9100.
If changing that port, change both configurations. For route mode in Compose,
change the target to `api:8000` and configure Prometheus `authorization` with
`type: Bearer` and a `credentials_file` mounted read-only into Prometheus. Its
contents must match the API's `METRICS_TOKEN`. Prometheus does not interpolate
that API environment variable into its YAML configuration automatically.
An absent or empty API token always denies route access, including a guessed
fallback credential.

Set `GIT_SHA` to `git rev-parse HEAD` before Compose startup to include the revision
in build info; it is `unknown` when not supplied. Router, evaluator, feature and
freshness versions and calibration dataset hash come from packaged runtime data.
Grafana stores the initial admin password in its volume; changing the environment
does not reset an existing admin account.

One process per container is the default. For multiple workers, set
`PROMETHEUS_MULTIPROC_DIR` before Python imports, use route mode, and share a
writable directory between workers. Clear it once before the supervisor starts,
never at individual worker startup. The supervisor must call
`prometheus_client.multiprocess.mark_process_dead(pid)` when a worker exits.
Gauges use `livesum`: per-worker sampling gauges add across workers. Standard
process collectors are single-process only. Prefer one process per container
for deployment state and budget gauges. Multiple separate-port listeners cannot
independently bind the same port.

## Cardinality and performance

The complete [metric catalog](metrics-catalog.md) lists every family and label.

All names start with `llmgw_`. Seconds histograms span 1 ms to 60 s, with a +Inf
bucket. Size histograms use bytes; attempts use count buckets. Configured aliases,
providers and deployments have bounded startup domains. Unknown values fold into
`other`. Reasons, outcomes, policies, tiers, layers and queues use enumerations.
No request ID, key, user, prompt, response, tag value or cache entry is a label.

HTTP endpoint buckets are chat completions, models, health, readiness and `other`
(including admin and unmatched paths). Request counters retain method and status
class; duration/size histograms use endpoint only to keep the collector heap small.
Exact cache lookup results describe Redis retrieval; served hits are the gateway
request `cache_status`. The entries gauge counts PostgreSQL cache metadata, not
all Redis keys. `combined` lookup duration includes validation and guard work;
`exact` lookup duration measures the Redis read.

Circuit state is 0 closed, 1 half-open, 2 open. Deployment EWMA and all timing
families use seconds. Budget ratio can exceed 1 under soft enforcement. Costs
and cache savings are notional configured prices, not provider invoices.

Tenant labels default off. `METRICS_TENANT_LABEL=true` selects at most
`METRICS_TENANT_LABEL_MAX=50` tenants by the previous 30 days' traffic at startup;
others fold into `other`. Selection stays fixed for the process lifetime so churn
cannot accumulate series. Restart to refresh it. Budget ratio updates on admission
only for selected capped tenants; there is no aggregate ratio for `other`.
Tenant rejections describe completed accounting records, not authentication
failures that cannot be attributed to a tenant.

`METRICS_SERIES_BUDGET=50000` bounds children using conservative family costs
including histogram buckets/count/sum/created. A binding beyond the budget returns
a no-op child and increments `llmgw_metrics_errors_total`. A very large configured
model registry can exhaust the budget: inspect that counter before interpreting
missing series. Fixed children are pre-bound; hot-path operations reuse cached
children with tuple lookups, without label dictionaries or network calls.
Instrumentation exceptions are swallowed and counted.

Single-process exposition emits samples only for children that have been used;
untouched labeled families still have HELP/TYPE declarations. This keeps startup
prebinding from expanding thousands of unused histogram buckets at every scrape.
The full registry retains those bindings for budget checks. Multiprocess
exposition uses the Prometheus multiprocess collector and does not apply this
single-process sparsity optimization.

Queues, circuits and Redis counters are sampled each second; cache inventory each
minute. Gauges can miss brief spikes, while counter deltas retain failures between
samples. Inventory queries have a 500 ms deadline. GC callbacks measure pauses;
the 100 ms loop probe measures scheduling lag. Inspect bucket exceedances as well
as quantiles, because a rare pause can hide behind a good p95.

## Stage timing and SLIs

`llmgw_stage_duration_seconds{stage}` uses one slotted context and exclusive
`perf_counter` marks for auth, route, admission, cache_lookup, execute, evaluate,
settle and log_enqueue. Unvisited stages record zero. Repeated visits accumulate.
Only chat completions receive stage timers; health checks and admin operations
do not contaminate authentication timing. HTTP metrics still cover all endpoints.
Stages include intervening Python work until the next mark; they are wall-time
attribution, not tracing spans. Settlement can finish after response delivery.
HTTP duration includes ASGI completion, so client wall time can be shorter.

`SERVER_TIMING_ENABLED=false` by default. Enabled headers report only timing known
before response headers, and omit later stream/settlement work. This is an operator
debug setting for chat requests; no tenant-controlled debug flag is implemented. Gateway overhead
subtracts all measured provider-attempt durations from gateway wall duration,
clamped at zero. See [SLO definitions](slo.md) for boundaries and limitations.

## JSON log schema

Request log lines contain `timestamp`, `level`, `event`, `request_id`, and, when
known, `tenant_slug`, `model_alias`, `route_outcome`, `cascade_outcome`. Completion
events add `method`, numeric `status` and `duration_ms`. Failure events can add
`exception_type`, provider/deployment, bounded reason and circuit transition fields.
Secrets are redacted. Operational JSON logs never add prompt or answer content.
Earlier opt-in database body logging is independent: leave
`LOG_REQUEST_BODIES=false` for content-free database storage.

`ACCESS_LOG_SAMPLE_RATE=1.0` samples successful completions; all statuses >=400
are logged. Repeated warning event names are limited to one per second with a
bounded 128-event cache. Error logs are never throttled.

Background quality jobs restore correlation from the durable gateway request ID,
tenant context and requested model. Their `request_id` is the gateway UUID
returned in `X-Gateway-Request-ID`; a caller-supplied `X-Request-ID` is available
on foreground logs. Batch-wide storage events have no single request identity.

## Services, dashboards and alerts

Use the bash or PowerShell commands in the README. Grafana refuses to start with
an empty `GRAFANA_ADMIN_PASSWORD`; anonymous access and signup are disabled.
Ports 3000 and 9090 bind to localhost. Named volumes retain configuration and
samples. `PROMETHEUS_RETENTION=15d` is configurable. Prometheus and Grafana each
have a 512 MiB limit; size retention and series count to suit the host.
Prometheus's local UI has no authentication and retains optional tenant metadata;
use an authenticated proxy before exposing it beyond a trusted network.

Add `--profile exporters` to start exporters for both Redis instances and
PostgreSQL. Their Prometheus targets show down while that profile is stopped.
Exporters publish no host ports. Alerts appear in Prometheus and the Grafana
Overview panel; Alertmanager delivery is out of scope.

| Dashboard | Contents |
| --- | --- |
| Overview | Traffic, errors, latency percentiles, tokens, cost, TTFT, alerts |
| Providers and Deployments | Provider latency, circuits and deployments |
| Cache | Hits, savings, freshness, embedder and writer |
| Routing and Quality | Decisions, verdicts, cascade and judge |
| Reliability Internals | Redis, DB, queues, GC, loop lag and stages |
| Tenants | Usage, budget ratio and rejections |

Variables select model, provider and tenant where applicable. Tenant panels are
empty when tenant labels are off. Rules include severity and runbook hints.
Recording rules compute expensive quantiles and multi-window SLO error ratios.
Regenerate dashboards, rules and test fixtures with:

```sh
uv run --directory backend --frozen python scripts/build_observability.py
```

Validate from the repository root, bash:

```bash
docker run --rm --entrypoint promtool -v "$PWD/observability/prometheus:/rules:ro" -w /rules prom/prometheus:v3.2.1 check rules alerts.yml
docker run --rm --entrypoint promtool -v "$PWD/observability/prometheus:/rules:ro" -w /rules prom/prometheus:v3.2.1 test rules rules.test.yml
```

PowerShell:

```powershell
docker run --rm --entrypoint promtool -v "${PWD}/observability/prometheus:/rules:ro" -w /rules prom/prometheus:v3.2.1 check rules alerts.yml
docker run --rm --entrypoint promtool -v "${PWD}/observability/prometheus:/rules:ro" -w /rules prom/prometheus:v3.2.1 test rules rules.test.yml
```

CI validates alert syntax/firing fixtures, catalog references, JSON, and profile
smoke. With the profile running and password in the environment, run:

```sh
uv run --directory backend --frozen python scripts/smoke_observability.py
```

## Reproducing qualification

Stop the development API and monitoring services while measuring, and run no test
jobs or other benchmark workloads. The generator and API subprocess must run in
the same Linux container on native storage (Topology A), not on the Windows
source bind mount. Default request and Redis timeouts remain unchanged.

The following Docker commands work in both bash and PowerShell, from the
repository root. A fresh test database is needed; create `gateway_test` if it
does not already exist. The benchmark creates and removes its own schema and
uses isolated Redis prefixes. The baseline revision is the final Phase 9 tree.

```sh
docker compose up -d --wait postgres redis redis-cache
docker compose --profile observability stop api prometheus grafana
docker compose build --build-arg WITH_SEMANTIC=false tests
git archive --format=tar -o backend/phase10-baseline.tar 18881e9 backend
docker compose run --name llmgw-observability-bench -d --entrypoint sleep tests infinity
docker exec -u root llmgw-observability-bench sh -c 'mkdir -p /tmp/current /tmp/baseline; cp -r /workspace/app /workspace/scripts /workspace/models.yaml /tmp/current/; tar xf /workspace/phase10-baseline.tar -C /tmp/baseline --strip-components=1; chown -R gateway:gateway /tmp/current /tmp/baseline'
docker exec -w /tmp/current llmgw-observability-bench python -m scripts.benchmark_metrics
docker exec -w /tmp/current llmgw-observability-bench python -m scripts.benchmark_observability --baseline /tmp/baseline --revision 206dd74 --output /tmp/benchmark-final.json
docker exec -w /tmp/current llmgw-observability-bench python -m scripts.benchmark_quality --baseline /tmp/baseline --revision 206dd74 --part escalation --escalation-tenths 1 --output /tmp/step0-escalation-final.json
docker cp llmgw-observability-bench:/tmp/benchmark-final.json backend/eval/reports/observability/benchmark-final.json
docker cp llmgw-observability-bench:/tmp/current/eval/reports/observability/scrape-micro.json backend/eval/reports/observability/scrape-micro-final.json
docker stop llmgw-observability-bench
docker rm llmgw-observability-bench
```

Use the revision actually being measured if repeating on a different runtime.
Capture `redis_evidence.py` before and after the run. The default scrape comparison
uses the configured 15-second interval; `--scrape-interval 0.05` enables an explicit
20 Hz stress experiment. Five primary triples and five scrape/control pairs are
saved per case, plus diagnostic stage samples and operation counts. Warm-up must
clear Redis errors and the health guard before traffic can be considered valid.

The local initial Grafana smoke password is stored in the current Windows user's
`%TEMP%/llmgw-phase10-grafana-password.txt`, outside the repository. Keep or reset
that initial password when reusing its named volume. Follow the README to restart
the profile after measurements. Optional exporters are excluded from the paired
qualification; their service overhead remains unmeasured.

Regenerate the qualification tables after raw artifacts and `verification.json`
are present (same command in bash and PowerShell):

```sh
uv run --directory backend --frozen python scripts/report_observability.py
```

## Deferred to later phases

Dashboard application (11), k6 and hardening (12), OpenTelemetry, log aggregation,
Alertmanager delivery, SaaS integrations, tenant-controlled Server-Timing, periodic
top-K reselection and shared multi-process circuit state.
