# Phase 11 backend checkpoint — incomplete

This is a development checkpoint, **not a completed milestone**. Milestone 1
remains in progress. Milestones 2 and 3 have not started. No milestone has been
pushed and there is no hosted CI qualification result. `gh auth status` reports
that this machine is not logged into any GitHub host; Git push credentials have
not been tested.

Implemented in this checkpoint:

- `325c62e`: atomic correction of hourly rollups after source updates, timestamp
  moves and deletions, including the racing-writer case and rollback recovery.
- `ce78fd5`: typed overview, savings, timeseries and distribution APIs; content-free
  request list/detail; keyset request/audit browsing; audit tenant-ID correction.
- `22e8871`: committed OpenAPI contract, common error envelope documentation,
  exporter, drift tests and CI check.
- `28f8942`: UTC correction queue independent of external writers' timezones.

Existing session authentication and static-token compatibility are retained.
The proxy gateway, executor, accounting, cache and Redis implementations were not
changed by this checkpoint. No new Redis operation was added to proxy handling.
Triggers execute during asynchronous usage persistence or external log mutations.
Content exclusion is enforced through SQL column projections, not response masking.

## Acceptance status

| Criterion | Status and evidence |
| --- | --- |
| 1. Admin sessions, browser token isolation, mutation audit | Backend auth and authenticated-actor tests pass; tenant-ID extraction corrected. Browser/BFF isolation pending because no frontend exists. Exhaustive mutation audit qualification remains open. |
| 2. Correct rollups, defined savings, million-row targets | Incremental/concurrent/idempotent/correction tests and hand-computed savings fixtures pass. Measurements are recorded separately below. Historical notional-price reconstruction is not implemented. |
| 3. All admin console pages and workflows | Not started. |
| 4. No proxy Redis calls or measurable latency impact | No new proxy Redis calls in code; requested paired polling benchmark and confidence intervals have not been performed. No latency-impact claim is made. |
| 5. All local and hosted checks | Backend lint, formatting, strict typing, schema drift and focused checks pass. See regression record below. Frontend checks do not exist yet; no hosted run. |
| 6. Optional tenant portal | Not started. |
| 7. Documentation, setup, screenshots, limitations | Backend setup, API contracts, savings and limitations are in docs/dashboard.md. Frontend architecture/setup, demo tooling and screenshots pending. |

## Regression record

An initial Windows/Python 3.12.10 full run completed in 957.74 seconds:
2,184 passed, 7 skipped, 4 failed. The initial full run started before later
checkpoint corrections and OpenAPI tests were added. Its failures were:

- `test_dashboard_api.py::test_browser_validation_and_audit_filters`: UUID strings
  were not recorded as audit tenant IDs; corrected and passed in focused reruns.
- `test_phase2_units.py::test_estimate`: the explicit table-list assertion predated
  Phase 11; updated to include admin and rollup tables.
- `test_cache_http.py::test_stats_filters_and_cache_validation` and
  `test_freshness.py::test_freshness_cache_paths[strict-exact]`: expected cache
  entries/hits were absent; Redis infrastructure warnings accompanied the run.
  Default Redis timeouts have not been relaxed.

Focused checks also exercise CLI interactive administrator creation, password
confirmation, rejection of command-line passwords, rollup backfill, schema export
and drift detection. This checkpoint does not claim a fresh all-green final full
suite or coverage parity with the previous phase's combined runtime/offline CI.

Final focused qualification:

- **Compose/Linux:** all 323 tests in the dashboard/auth/CLI/OpenAPI, freshness,
  foundation-schema and cache-inventory batch pass (67.90 seconds), without
  changing runtime deadlines. The test container mounts docs read-only so the
  committed OpenAPI file is available.
- **Windows:** the same batch has 322 passes and the intermittent cache-inventory
  failure (136.45 seconds). Two subsequent standalone invocations of that cache
  case passed. Its failing response showed a complete inventory scan but a missing
  entry, with cache-Redis startup/command errors; causality is not established.
  Only assertion diagnostics were added; cache/proxy behavior is unchanged.
- Offline routing training checks pass (2 tests). The optional evaluation
  dependencies were removed again using `uv sync --directory backend --frozen`;
  the normal strict type-check command passes in that environment.
- Combined local line coverage is **99.9254%**. Dashboard API/schema/service,
  rollup service, admin auth API/service, audit middleware and CLI each have
  **100%** coverage. This combines the initial full run and later focused/offline
  runs, not a fresh final full-suite run. CI now enforces 90% for these modules.
- Lint, formatting, strict typing, OpenAPI drift and whitespace checks pass.
- The API image builds with `WITH_SEMANTIC=false`; migrations reach `0013`,
  `/readyz` returns 200, and all six new read endpoints return 200 over HTTP
  against the running Compose service. No persistent admin credentials were
  created during this smoke check.

## Measurement method

The benchmark creates a separate, randomly named database schema, inserts synthetic
request logs directly, verifies exact raw/rollup equality for request counts,
prompt/completion tokens and cost, then measures six endpoint cases. It removes
only its own schema on exit. There are five warmup calls followed by 100 sequential
samples per case. Reported p95/p99 use nearest rank; p50 uses the median. Requests
are measured through ASGI middleware, authentication, validation, SQL and response
serialization on Windows, with PostgreSQL in the existing Docker stack. TCP HTTP
transport is excluded. Access logging and Prometheus collection are disabled.
The deep request cursor is positioned at 90% of the raw population.

### Million-row observations

Raw samples: [aggregation.json](aggregation.json). One million synthetic logs,
one tenant, two requested aliases and one provider produced 2,224 rollup rows.
This is a limited cardinality fixture, not a worst-case capacity claim.

| Endpoint | p50 ms | p95 ms | p99 ms |
| --- | ---: | ---: | ---: |
| Overview | 16.731 | 23.752 | 50.586 |
| Timeseries | 16.481 | 36.768 | 65.518 |
| Distribution | 12.811 | 26.281 | 53.698 |
| Savings | 11.909 | 24.027 | 47.714 |
| Requests, first page | 9.011 | 27.722 | 49.837 |
| Requests, 900,000-row position | 9.174 | 15.238 | 20.649 |

The overview/timeseries p95 target of 300 ms and request-browser target of 200 ms
were met in this transport and fixture. Seed insertion took 22.170 seconds;
100 rollup batches took 144.739 seconds. A 100-row late insertion's rollup took
4.473 seconds, and an idempotent no-op scan took 2.211 seconds. Incremental/no-op
scan cost is a remaining scalability concern; a bounded work queue should be
considered during hardening. Raw and rolled totals matched exactly: 1,000,000
requests, 449,500,000 prompt tokens, 99,500,000 completion tokens, cost 700.00000000.

The first attempt failed in late-row fixture preparation after a 300-second
benchmark-only command timeout and did not yield a complete report. The saved
run uses a materialized 100-row source before record expansion. Normal gateway
timeouts were not changed. Redis and budget-maintenance infrastructure warnings
occurred during app lifecycle; these read endpoints use static admin authentication
and do not depend on Redis. This run provides no evidence about proxy Redis health
or proxy latency impact.

No tests run concurrently with the measurement. This is not Compose HTTP/e2e,
multi-instance load testing, the polling impact experiment, or frontend measurement.
The synthetic benchmark fixture is not the requested demo-data CLI.

From the repository root in **bash**:

```bash
uv run --directory backend --frozen python -m scripts.benchmark_dashboard --rows 1000000 --samples 100 --output eval/reports/dashboard/aggregation.json
```

In **PowerShell**:

```powershell
uv run --directory backend --frozen python -m scripts.benchmark_dashboard --rows 1000000 --samples 100 --output eval/reports/dashboard/aggregation.json
```

Database settings come from the normal gateway environment. No provider call is
made and no usable benchmark API key is printed or stored in the report.

## Remaining work

Milestone 1 still needs provider/system/tenant-summary APIs, typed contracts for
older admin endpoints, periodic worker lifecycle integration, demo-data creation
and purge, exhaustive audit checks, final coverage parity and migration/performance
qualification, and the paired proxy experiment. Analytics currently require UTC
hour-aligned ranges of at most 93 days; historical budget/limit snapshots are null.
Histogram percentile tolerance is one containing bucket width; overflow is null.
Routing/cascade savings subtract recorded cache savings before actual cost to
avoid double counting. Registry prices and tenant permissions are read at rollup
time, not reconstructed historically. These decisions need review before release.

Milestone 2 is not started: no pinned frontend toolchain, Next.js application,
BFF, dashboard service, generated TypeScript client, frontend CI, browser tests,
accessibility/build measurements or screenshots. Milestone 3 is not started.
Provider credential editing, signup, email, payments, SSO, mobile apps and k6 remain
outside this phase. Benchmarking and hardening beyond this phase's dashboard
qualification remain deferred to Phase 12.
