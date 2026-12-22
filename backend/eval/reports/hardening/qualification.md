# Phase 12A qualification

Phase 12A addresses accounting identity, ingress bounds, production defaults and operations. The checkpoint already matched remote `main`; the `phase-11-complete` tag was pushed. The Phase 12A branch is for review before merge.

| Rank | Finding | Disposition |
| --- | --- | --- |
| High | Callers controlled an identifier shared by Redis settlement and PostgreSQL request persistence. Request log insert deduplication could suppress a separate request's record. | Fixed. The server owns the UUID. The existing `X-Request-ID` correlation header stays separate. |
| High | A missing result after rebuilding a budget counter could reach the skipped-accounting path even with Redis configured to fail closed. | Fixed. An unavailable accounting result now returns HTTP 503 under fail-closed policy. Configured fail-open accounting remains observable. |
| High | Production could accept reused or trivially repeated gateway secrets, inherit development database credentials, and run demo seeding. | Fixed for the checked cases. Production startup checks independent gateway secrets, rejects the development DB credential and disables request-body logging. Production CLI refuses demo seeds. Operators still own DB password strength and secret delivery. |
| High | Runtime images shipped known vulnerabilities in Debian packages and bundled build tools. | Apply signed Bookworm updates at build time. API runtime drops `pip` and `uv`; dashboard runtime drops `npm` and `npx`. See [image audit](image-audit.json) and [runtime exposure notes](../../../../docs/security.md). |
| Medium | The declared body length path converted the entire header to an integer and receive buffering grew with the number of chunks. Non-chat body reads did not share the ingress time budget. | Fixed with bounded numeric conversion, byte-counted buffering and a common ingress deadline. |
| Medium | Exact request deletion can race an in-flight store. | Known limit documented in Phase 7B and the operations runbook. Use a tenant, model or tag generation bump when a barrier is required. |
| Medium | A cache-generation test shared its injected refresh error with live background tasks. Concurrent refreshes could change the asserted counter. | Fixed the test by stopping background tasks before measuring the explicit refresh. Separate propagation tests still exercise the workers. |
| Medium | Scan cost of the rollup ledger at high cardinality, earlier Windows cache-inventory instability, and recovery of in-flight or dropped best-effort records remain incompletely characterized. | Retained as open evidence gaps. |

## Final closeout Redis admission

Before this change, the combined script deduplicated the budget hold but could debit the rate buckets again on a replay. A replay with a live rate reservation now reads the current rate headers without writing the buckets. Once settled, the budget completion record or expiring rate-only receipt rejects the same accounting ID. This is internal replay protection within the lifetime of the Redis records. Every HTTP request still gets its own server-generated ID. The gateway does not automatically retry ambiguous admission or top-up writes.

| Fault | Observation |
| --- | --- |
| Command undelivered, Redis error before writes, or dispatch deadline expiry | Protected admission returned `503 redis_unavailable` and left no reservation. The pre-write failure is a server-side script error. The socket deadline failure is injected. The existing HTTP ingress deadline test verifies the separate request deadline. |
| Pool exhaustion | Holding the batcher's only connection returned `503 redis_unavailable`. Admission recovered when the connection returned to the pool. |
| Reply lost after commit | A real Redis write completed before the connection error was injected. Admission returned `503 redis_unavailable`. Replay with the same internal ID through an independent pool preserved the original RPM and TPM buckets and at most one budget hold. Duplicate settlement left zero reserved and recorded the charge once. The rate-only replay case also passed. |
| Cancellation after a reservation committed | The canceled task did not return an admission. Replay preserved the same rate and budget holds. The separate recovery case expired the orphaned budget hold via Redis reaping and verified the rate hold TTL. |
| Cancellation or lost reply during rebuild lease acquisition | Existing owner-checked cleanup removed the original lease and preserved a successor's lease. If cleanup cannot reach Redis, the 30-second lease expires. |

The default-timeout probe returned `200` and `429` for both concurrent pairs. It did not reproduce the historical `503` or a burst. The primary gateway recorded zero Redis errors across the RPM pair and one measured admission command taking 2.13 ms. Redis recorded a 1 ms command event and a 2 ms AOF write event with zero slow-log entries, zero delayed fsyncs, and no save or rewrite in progress at the snapshots. The primary event-loop histogram included two samples above 25 ms and at most 50 ms, without a failed request. These samples cannot attribute the earlier bursts to Redis execution, persistence, connection pooling, or event-loop delay. The earlier recorded lost reply establishes one request's commit outcome. It does not establish the cause of the reply loss or the separate default-timeout 503. [Default-timeout probe](closeout-redis-probe.json)

## Exact-request invalidation and bounded cleanup

Exact deletion removes the Redis value and matching PostgreSQL record. A completion already in flight can enqueue a replacement, and an already queued writer can run after deletion. A local writer check would miss other instances. A Redis-only marker would leave the PostgreSQL store and read-through path unprotected. The closeout documents the operational barrier through tenant, model or tag generation and leaves request deletion best effort. [Operations runbook](../../../../docs/operations-runbook.md)

A Linux gateway on Docker Desktop processed one 1,000-request mixed mock workload with up to eight concurrent client requests after a 40-request warm-up. It observed 216 exact hits, 100 completed streams, 100 client disconnects, 100 stream errors, 95 successful second-attempt replies, and 96 successful fallbacks. The 3 HTTP 503 rows in PostgreSQL were `provider_unavailable`. Admission Redis had one prewarm error and recorded no command errors during the run. Combined Redis client counts include the other disposable gateway on the same dependency stack. [Resource observations](closeout-resource-check.json)

| Sample | FDs | RSS KiB | PostgreSQL connections | Admission / cache Redis clients | Async tasks | Pending budget / usage / cache writer |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Before warm-up | 57 | 105,208 | 2 | 87 / 6 | 12 | 0 / 0 / 0 |
| After warm-up | 71 | 108,088 | 8 | 87 / 6 | 12 | 0 / 0 / 0 |
| After mixed requests | 71 | 113,272 | 8 | 87 / 6 | 12 | 0 / 0 / 0 |
| After client close and 12 s cleanup | 61 | 113,128 | 8 | 87 / 6 | 12 | 0 / 0 / 0 |

The warmed PostgreSQL pool retained eight open connections within its ten normal slots. No DB connections were checked out at cleanup. All deployment slots, queue depths, pending settlements and batch tasks returned zero. The warmed connection pool, bounded 1,000-entry request diagnostics buffer and Python allocator retention are consistent with RSS remaining above baseline. The samples do not isolate their individual memory contributions or establish a long-duration bound.

## Acceptance

| # | Criterion | Result | Evidence |
| ---: | --- | --- | --- |
| 1 | Phase 11 merged and checkpointed | PASS | Remote branches shared `4ff5aec`. The checkpoint tag was pushed after exact-SHA CI confirmation. |
| 2 | Previous qualification gaps inventoried | PASS | [Previous phase audit](previous-phase-audit.md). |
| 3 | Tenant isolation and authentication | PARTIAL | Focused auth and dashboard browser checks, and Compose tenant-key rejection on admin routes. Exhaustive cross-instance authorization and judge-policy matrix remains open. |
| 4 | Production secret and input validation | PARTIAL | Focused secret, body, ingress and API validation checks. Complete field-by-field boundary grid, including explicit message count and maximum-token qualification, remains open. |
| 5 | Concurrent admission, reservation and settlement | PARTIAL | Two independent processes share one admission service in the Compose probe. Existing tests exercise replay and settlement. Cross-process restart and top-up arithmetic under outage remain open. |
| 6 | Provider failure, fallback and circuit breaker | PARTIAL | Mock fallback over HTTP and component checks. Compose timed circuit recovery and complete live transport fault grid remain open. |
| 7 | Infrastructure failure and recovery | PARTIAL | Isolated Redis and PostgreSQL stops. Complete pub/sub, process, queue, rollup and console scenarios remain open. |
| 8 | Resource cleanup and graceful shutdown | PARTIAL | Bounded request sample and component shutdown tests. Repeated process churn, leak slope and cancellation during every phase remain open. |
| 9 | Accounting and savings | PARTIAL | Hand-computed rollup fixture and individual accounting tests cover core paths. Full joint per-scenario reconciliation across all layers remains open. |
| 10 | Database migration and backup/restore | PARTIAL | Isolated clean chain, synthetic archive restore, 0014 to 0013 to 0014 round trip with populated data, and small-fixture plan inspection. Broader historical fixtures and scale plans remain open. |
| 11 | Production-oriented configuration and smoke | PASS | Separate explicit migration/run configuration. Isolated mock rollout and dependency smoke. Single-host topology. Public TLS termination and real deployment are operator tasks. |
| 12 | Failure metrics and representative alerts | PASS | Prometheus rules and fixtures passed. The representative `RedisFailOpen` alert fired and cleared against a live isolated Redis outage. |
| 13 | Backend and frontend regression | PASS | Phase 12C local Docker run passed 2,240 backend tests with 8 skips; 2 offline routing tests passed; dashboard lint, strict types, 6 unit tests, build, bundle scan, and 5 Playwright console tests passed. See [validation receipt](phase12c-validation.json). |
| 14 | Final local and hosted CI | PARTIAL | Full local runtime, offline and combined coverage gates passed. Hosted completion remains pending for the final commit. |
| 15 | Experimental and real-model requirements | PASS | [Previous phase audit](previous-phase-audit.md), [routing runbook](../../../../docs/routing-runbook.md) and [cascade runbook](../../../../docs/cascade-runbook.md). |

## Recovery, accounting and resources

The [failure matrix](failure-matrix.json) uses the [patched-image run](compose-patched-images.json) for measured durations. The default-timeout [first probe](compose-probe.json) observed HTTP 503 for the Redis admission outage and HTTP 503 readiness during the PostgreSQL outage. A subsequent default-timeout run under concurrent local validation returned 503 and 429 during the admission pair. The [expanded functional run](compose-recovery.json) and patched-image run override the Redis timeouts to 200 ms. They return 200 and 429 for both concurrent pairs, record cache Redis recovery, and measure readiness separately from functional completion. These times include Compose start and HTTP polling. A restored dependency cannot reconstruct best-effort usage rows that were dropped before persistence.

The [accounting verification](accounting-verification.json) records the common cost and savings formulas. The expanded Compose run verified persisted ordinary cost of `0.00001000` and exact-hit cost of `0.00000000`, with `0.00001000` of cache savings. Both have the same notional request-time snapshot. The hand-computed dashboard fixture uses a 1.40 notional historical rollup estimate, 0.45 accounted cost and 0.20 cache savings, yielding 0.75 routing/cascade savings and 0.95 overall. Provider-reported usage and estimated usage are distinguished. Unobservable charges from failed upstream attempts remain unknown. The client-visible returned answer may omit discarded and judged tokens that the gateway accounts separately.

In the first local mock run, 80 serial requests after warm-up left the API at 33 file descriptors and 111,128 KiB RSS at both samples. This is a short observation on Docker Desktop. It does not establish a leak bound, long-run pool stability or shutdown behavior during interruption.

The [final-runtime Compose repeat](compose-final-runtime.json) restored three tenants, three keys, 124 request rows, 121 attempt rows and a single Alembic version row. The disposable database ran `upgrade 0013` followed by `upgrade head` and reported `0014`. In a separate [populated round trip](migration-roundtrip.json), downgrade and re-upgrade preserved the synthetic entities and 64 log rows at `0.01852000` total cost. Rollup reconciliation drained the dirty-hour queue and estimated the baseline for all 64 rows after the downgrade removed their snapshots. [Query plans](query-plans.txt) show index use for key lookup and planner-selected scans and sorts for the small synthetic request and rollup tables. Those plans do not establish scale performance.

## Checks and commands

The first focused backend run passed 62 tests on Windows/Python 3.12.10. The security/accounting batch passed 26 tests, with some overlap with the first batch. An initial local full run recorded 2,206 passes, 8 skips and 2 failures. The failures were corrected by updating the existing production-secret fixture and providing an ingress-clock fallback for standalone middleware. The corresponding retests passed. Chromium ran four console Playwright tests including accessibility on the patched images and skipped the opt-in measurement and screenshot specs. The production dashboard build ran the bundled static asset canary scan. Runtime image checks found no `.env` file under `/app` and reported UID 10001 for API and 1000 for dashboard. Python locked runtime, development and evaluation package audits and Node dependency audits reported zero known findings in their feeds. The [image audit](image-audit.json) records the Debian findings that package-only audits miss. See [local check results](local-checks.json) for individual results.

The final Linux runtime rerun used four local shards with separate Redis logical databases. It passed 2,212 tests with 8 skips and reached 99.5384% runtime line coverage. The same per-module floors used by hosted CI passed. Combining those traces with the two earlier Windows offline routing tests on unchanged training code gave 9,531 of 9,532 statements covered, or 99.9895%. The floor remained 99.9808%. The latest offline Windows replay encountered an installation timeout; the earlier offline pass supplied the local combined trace.

In the [live alert probe](live-alert.json), an isolated development stack used the documented fail-open policy. Four mock requests completed while its admission Redis was stopped. Prometheus reported `RedisFailOpen` firing in 56.447 seconds after the probe requests, then clear 323.646 seconds after Redis had returned to ready. The alert's five-minute lookback retains the outage signal after recovery. Production Compose uses fail-closed admission.

Final hosted workflow status is revision-specific. See [branch workflow runs](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions?query=branch%3Aphase12a-system-hardening). The Phase 11 green runs qualify the checkpoint only.

From the repository root in Bash or PowerShell:

```sh
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests scripts ../examples
uv run --directory backend --frozen python -m scripts.export_openapi --check
uv run --directory backend --frozen python -m scripts.qualify_hardening --output eval/reports/hardening/compose-probe.json
npm --prefix dashboard run lint
npm --prefix dashboard run typecheck
npm --prefix dashboard test
npm --prefix dashboard run check:api
npm --prefix dashboard run build
```

For the backend suite and combined coverage, reproduce the commands in the unchanged [CI workflow](../../../../.github/workflows/ci.yml) using a disposable `gateway_test` database. Browser setup in both shells is in the [dashboard guide](../../../../docs/dashboard.md). Use [production deployment](../../../../docs/production-deployment.md) and the [operations runbook](../../../../docs/operations-runbook.md) for operator commands.
