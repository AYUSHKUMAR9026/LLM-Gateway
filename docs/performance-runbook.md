# Phase 12B performance runbook

The suite uses provisional hardening baseline `bd9ba23033d9ff5f9f6ea6444c7ba0b3187779de`.
The mock upstream is deterministic and uses a loopback OpenAI-compatible HTTP endpoint.
The benchmark creates synthetic tenants and never needs a commercial-provider key.
See the [frozen methodology](../backend/eval/reports/performance/methodology.md) and
[progress log](../backend/eval/reports/performance/progress.md).

## Isolated Compose setup

Run from the repository root. Keep other load and validation jobs idle during timing.
Topology A runs the gateway on the host. In topology B the gateway and mock share
one process and k6 runs in a separate process in the same container. Topology C
runs separate gateway processes behind a local proxy. All dependency services use
an isolated Docker project.

### Bash

```bash
export POSTGRES_DB=gateway_perf POSTGRES_PORT=18532 REDIS_PORT=18579 CACHE_REDIS_PORT=18580
export PERFORMANCE_COMMIT="$(git rev-parse HEAD)"
export PERFORMANCE_TREE_CLEAN=0
if git diff --quiet HEAD; then export PERFORMANCE_TREE_CLEAN=1; fi
perf=(docker compose --env-file /dev/null -p gateway-phase12b -f docker-compose.yml -f compose.performance.yml)
"${perf[@]}" up -d --wait postgres redis redis-cache
"${perf[@]}" build perf
mkdir -p backend/eval/reports/performance/raw
chmod a+w backend/eval/reports/performance/raw
uv run --directory backend --frozen python -m scripts.performance environment eval/reports/performance/environment.json
"${perf[@]}" run --rm -T perf alembic upgrade head
perf_run() { "${perf[@]}" run --rm -T perf python -m "$@"; }
```

### PowerShell

```powershell
$env:POSTGRES_DB = 'gateway_perf'
$env:POSTGRES_PORT = '18532'
$env:REDIS_PORT = '18579'
$env:CACHE_REDIS_PORT = '18580'
$env:PERFORMANCE_COMMIT = (git rev-parse HEAD).Trim()
git diff --quiet HEAD
$env:PERFORMANCE_TREE_CLEAN = if ($LASTEXITCODE -eq 0) { '1' } else { '0' }
$empty = New-TemporaryFile
$perf = @('compose','--env-file',$empty.FullName,'-p','gateway-phase12b','-f','docker-compose.yml','-f','compose.performance.yml')
docker @perf up -d --wait postgres redis redis-cache
docker @perf build perf
uv run --directory backend --frozen python -m scripts.performance environment eval/reports/performance/environment.json
docker @perf run --rm -T perf alembic upgrade head
function perf_run { docker @perf run --rm -T perf python -m @args }
```

The following commands work with either shell helper. Use a distinct output path when
repeating a run. The output filename also determines the location of request-level raw
artifacts. The preflight file records the host and Docker Desktop limits separately
from the container measurements.

For Phase 12B.2, use a fresh benchmark Compose project and unused loopback ports for
each qualification series. Keep previous volumes for diagnosis. Budget maintenance scans
all budgeted tenants, including fixtures from earlier runs. Record the initial tenant count
and include only synthetic tenants. The arrival and soak runner saves a line-buffered
`.resources.jsonl` journal, and leaves `.partial.events.json` when interrupted before
compression. The five-second sampler records both UTC and monotonic measurements. A
duration-qualified run needs at least 95% complete periodic samples, resource sample gaps
of at most ten seconds, a wall-versus-monotonic difference of at most two seconds, and
an elapsed time from the requested duration through ten seconds beyond it.

Use the same arrival profile and gateway configuration for short rate steps and the
ten-minute repeat. Apply the original p95 limit of 250 ms, unexpected error rate below 1%,
zero dropped iterations and usage records, zero settled reservations remaining, and at
least 99% of the offered rate. Review resource and queue trends separately. The continuity
checks and the rate threshold do not replace those reviews. Run the following commands
with either shell helper from the fresh project setup above.

```text
perf_run scripts.performance_load arrival --duration 30s --rate 20 --output /evidence/raw/load/closeout-arrival-20.json
perf_run scripts.performance_load arrival --duration 30s --rate 40 --output /evidence/raw/load/closeout-arrival-40.json
```

At the highest passing rate, substitute that rate for 40 in a separate invocation with
`--duration 10m --output /evidence/raw/load/closeout-sustained.json`. Stop the sweep at
the first failed threshold and preserve the output. The basic load profile measures
streamed and non-streamed completions with the fixed powerful mock tier. Use
`--mode supported` for the workload with exact caching, rules and cascade. It sends
ordinary non-streaming requests through automatic routing and explicitly selects the
powerful mock tier for streaming and structured requests. Check the accounting export
for exact hits, multiple tiers and cascade escalations before accepting a mixed soak.

```text
perf_run scripts.performance_load arrival --mode supported --duration 30s --rate 20 --output /evidence/raw/load/closeout-supported-arrival-20-v3.json
perf_run scripts.performance_load soak --mode supported --duration 30m --rate 20 --output /evidence/raw/load/closeout-final-soak-20.json
perf_run scripts.performance_http exact-cache --repeat-profiles 0 50 75 90 --concurrencies 4 --output /evidence/raw/closeout-exact-cache.json
perf_run scripts.performance_http exact-cache --repeat-profiles 50 90 --concurrencies 4 --warm-cache --output /evidence/raw/closeout-exact-cache-warm.json
perf_run scripts.performance_http comparative-benchmark --concurrencies 4 --output /evidence/raw/closeout-comparative-benchmark.json
perf_run scripts.performance_dashboard --output /evidence/raw/closeout-dashboard-impact.json
perf_run scripts.performance_http comparative-benchmark --comparative-modes semantic-experimental --concurrencies 4 --output /evidence/raw/closeout-semantic-experimental.json
```

The comparative runner uses the same scripted rejection share for both arms of
every case. Scripted rejection responses are counted separately from transport
successes and policy rejections. The new comparison uses the frozen trace and
mock pricing, with a lower concurrency than the earlier C20 windows. Report the
two configurations separately. The experimental semantic mode runs independently.

In supported mode, every fifth request uses a unique prompt so the cache cannot
warm to an all-hit workload. The pre-soak report must show hits, misses and
escalations. On a Windows host, check `Microsoft-Windows-Kernel-Power` events
506 and 507 against the journal if the clock guard trips. The guard stops arrival
and soak runs when sampled UTC and monotonic elapsed time differ by more than two
seconds. Resume from a fresh evidence filename and an awake host session.

For strict mypy, use the Linux test image and its locked runtime and development
dependencies. The Windows environment with the offline evaluation group installed
loaded NumPy stubs that could not be parsed with the project's Python 3.11 target.
The Docker environment passed strict mypy without an override. From the checkout
root in Bash or PowerShell:

```text
docker compose -p phase12b-validation --profile test build tests
docker compose -p phase12b-validation --profile test run --no-deps --rm -T --entrypoint /app/.venv/bin/mypy tests app tests scripts ../examples
```

```text
uv run --directory backend --frozen python -m scripts.performance manifest eval/reports/performance/benchmark-manifest.json
uv run --directory backend --frozen python -m scripts.performance trace eval/reports/performance/raw/mixed-workload.json --profile mixed
perf_run scripts.performance_load smoke
perf_run scripts.performance_load baseline --duration 30s
perf_run scripts.performance_load arrival --duration 30s --rate 15 --output /evidence/raw/load/arrival-15.json
perf_run scripts.performance_load arrival --duration 30s --rate 30 --output /evidence/raw/load/arrival-30.json
perf_run scripts.performance_load arrival --duration 30s --rate 60 --output /evidence/raw/load/arrival-60.json
perf_run scripts.performance_load arrival --duration 30s --rate 100 --output /evidence/raw/load/arrival-100.json
perf_run scripts.performance_load ramp --duration 8s --max-vus 100
perf_run scripts.performance_load stress --duration 12s --rate 30
perf_run scripts.performance_load spike --duration 10s
perf_run scripts.performance_load soak --duration 30m --rate 60
perf_run scripts.performance_http gateway-overhead --requests 50 --output /evidence/raw/gateway-overhead.json
perf_run scripts.performance_http exact-cache --concurrencies 20 --output /evidence/raw/exact-cache.json
perf_run scripts.performance_http exact-cache --concurrencies 20 --warm-cache --output /evidence/raw/exact-cache-warm.json
perf_run scripts.performance_http comparative-benchmark --concurrencies 20 --output /evidence/raw/comparative-benchmark.json
perf_run scripts.performance_http routing --requests 200 --concurrencies 20 --output /evidence/raw/routing.json
perf_run scripts.performance_http cascade --requests 200 --concurrencies 20 --output /evidence/raw/cascade.json
perf_run scripts.performance_admission_probe
perf_run scripts.performance_reservations
perf_run scripts.performance_dashboard --output /evidence/raw/dashboard-impact.json
perf_run scripts.performance_replicas scalability --output /evidence/raw/scalability.json
perf_run scripts.performance_replicas resilience-under-load --output /evidence/raw/resilience-under-load.json
perf_run scripts.benchmark_dashboard --tcp --rows 10000 --tenants 50 --samples 20 --output /evidence/raw/db-10000.json
perf_run scripts.benchmark_dashboard --tcp --rows 100000 --tenants 50 --samples 20 --output /evidence/raw/db-100000.json
perf_run scripts.benchmark_dashboard --tcp --rows 1000000 --tenants 50 --samples 20 --output /evidence/raw/db-1000000.json
uv run --directory backend --frozen python -m scripts.performance_routing --decisions 10000
uv run --directory backend --frozen python -m scripts.performance_semantic
uv run --directory backend --frozen python -m scripts.qualify_hardening --traffic-rps 24 --traffic-window 5 --output eval/reports/performance/raw/resilience-dependencies.json
uv run --directory backend --frozen python -m scripts.performance_report
```

For an isolated profiler diagnostic, substitute the following command into the Compose session.
Its report belongs under the profiler directory, separate from the timed overhead report.

```text
perf_run cProfile -o /evidence/raw/overhead-profile.prof -m scripts.performance_http gateway-overhead --pairs 1 --requests 12 --delays 50 --concurrencies 5 --output /evidence/raw/profile/overhead-profile.json
```

The interrupted overhead sweep retained its original paths. These commands rerun the
affected 50 ms concurrency levels and the 300 ms cases. The report publisher selects
complete cases and indexes all sources.

```text
perf_run scripts.performance_http gateway-overhead --requests 50 --delays 50 --concurrencies 10 20 50 --output /evidence/raw/gateway-overhead-retry-50.json
perf_run scripts.performance_http gateway-overhead --requests 50 --delays 300 --output /evidence/raw/gateway-overhead-retry-300.json
```

### Compose semantic development split

Bash mounts the committed fixture read-only.

```bash
"${perf[@]}" run --rm -T -v "$PWD/backend/eval/semantic_pairs.jsonl:/fixtures/semantic_pairs.jsonl:ro" perf python -m scripts.performance_semantic --dataset /fixtures/semantic_pairs.jsonl
```

PowerShell uses the same mount.

```powershell
$dataset = (Resolve-Path 'backend/eval/semantic_pairs.jsonl').Path
docker @perf run --rm -T -v "${dataset}:/fixtures/semantic_pairs.jsonl:ro" perf python -m scripts.performance_semantic --dataset /fixtures/semantic_pairs.jsonl
```

For topology A, start and migrate the same Docker dependencies, then run the gateway comparison
from the host in either shell.

```text
uv run --directory backend --frozen python -m scripts.performance_http gateway-overhead --requests 50 --output eval/reports/performance/raw/gateway-overhead-host.json
```

k6 measures buffered SSE completion latency. The Python HTTP harness also measures time
to first content and inter-chunk gaps. The dashboard interference harness drives the authenticated
backend endpoints. The [Phase 11 Playwright procedure](dashboard.md) drives the rendered console.

## Validation and cleanup

- Use the existing backend and dashboard workflows for integration and coverage. The performance
  smoke job verifies deterministic inputs and isolated mock execution without shared-runner latency gates.
- Preserve aggregate and compressed raw evidence along with failed run logs. Cost data is simulated in
  notional USD. Run the backend and frontend validation commands in the [hardening report](../backend/eval/reports/hardening/qualification.md).
- Stop the benchmark project with `"${perf[@]}" down` in Bash or `docker @perf down` in PowerShell.
  In PowerShell remove the empty interpolation file with `Remove-Item -LiteralPath $empty.FullName`.
  The volume remains available for accounting reconciliation.
