# Final reliability closeout progress

## Starting point

- Working branch `phase12-reliability-closeout` starts from `6d834c2905535d25cbc463df6a54fa3c90a85791`. Remote `main` is `bd9ba23033d9ff5f9f6ea6444c7ba0b3187779de`; the annotated `phase-11-complete` tag peels to `4ff5aec18b1bd1820bf66ee756661e9d2ee02cf9`.
- GitHub's public Actions API reports completed successes for the starting SHA in [CI](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/50981608788), [Dashboard](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/50981608816), and [Performance smoke](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/50981608819). GitHub CLI has no authenticated session.
- The checkout is inside OneDrive. Existing worktrees and repository history were preserved.

## Completed

- Redis admission replay, fail-closed fault tests, and a default-timeout production Compose probe. The change and caveats are in [qualification.md](qualification.md). Raw diagnostic observations are in [closeout-redis-probe.json](closeout-redis-probe.json).
- Windows Python 3.12 passed 82 Redis, batch, and settlement tests and 11 targeted reruns including actual pool exhaustion. An earlier overlapping Redis and cascade run passed 96 tests. Linux strict mypy checked 244 files.
- Two-instance RPM, TPM, hard-threshold overshoot, cache isolation and dashboard sums passed at default timeouts. The joint accounting gate remains partial. See [accounting-verification.json](accounting-verification.json) for the 20 separate focused passes and unjoined scenarios.
- Graceful restart during non-stream and streaming requests and missed Redis publications passed in [closeout-failure-probe.json](closeout-failure-probe.json). The [failure matrix](failure-matrix.json) retains open outage and worker checks.

## Completed closeout evidence

- Container comparison used fresh Trivy data. API Debian findings changed from 2 critical / 77 high on Bookworm to 0 critical / 51 high on Trixie. Dashboard findings changed from 1 critical / 9 high on Debian to 0 reported on Alpine. The residual Debian packages and CVEs are recorded without suppressions in [closeout-image-scan.json](closeout-image-scan.json). The image change was checked with migration 0014, pgvector distance smoke, dashboard build and browser checks, and a read-only runtime smoke where available. Python and Node dependency audits were rerun. The optional semantic CPU Torch dependency was updated to the clean audited 2.13.0 lock.
- The bounded mixed mock resource sample and exact-request invalidation analysis are recorded in [closeout-resource-check.json](closeout-resource-check.json) and [qualification.md](qualification.md). No pending reservations, queue entries, checked-out DB connections, or active slots remained after cleanup. RSS stayed about 5 MiB above warm-up and is not attributed conclusively.
- Queue saturation and rollup interruption receipts are saved in [closeout-queue-rollup.json](closeout-queue-rollup.json). A blocked usage writer persisted 3 of 12 and dropped 9 best-effort rows, recovering in 82 ms. The interrupted rollup transaction recovered in 109 ms; repeating backfill created no further batches.
- A dashboard-to-backend outage returned sanitized 502 and recovered after the API restart. See [closeout-dashboard-outage.json](closeout-dashboard-outage.json) and [failure-matrix.json](failure-matrix.json).
- Resumed host checks passed dashboard lint, strict typecheck, 6 unit tests, OpenAPI drift, production build and the 19-asset bundle scan. Backend Ruff and format checks passed on 277 files. OpenAPI drift also passed.

## Current milestone and remaining commands

- **Current:** push the completed development branch, verify hosted CI on the exact commit, then prepare `release/v1.0-rc` and a draft PR if GitHub authentication is available.
- The resumed backend suite passed 2,240 tests with 8 skips. Offline routing evaluation passed 2 tests. Combined coverage passed at 99.9895%, above the unchanged 99.9808% gate. Strict Linux mypy checked 245 files; Ruff, formatting and OpenAPI drift passed.
- Dashboard lint, strict typecheck, 6 unit tests, API drift, production build and 19-asset bundle scan passed. Compose-backed Playwright passed 5 console tests including accessibility checks for Overview, Tenants, Requests, Insights, Providers and System.
- The fresh mock demo stack migrated successfully. Fallback returned HTTP 200. `auto` cascade returned `42` after three attempts and three cascade steps. A repeated exact request changed from miss to hit with zero attempts on the hit. [Demo receipt](phase12c-demo-smoke.json). No provider calls were made.
- Final validation details: [phase12c-validation.json](phase12c-validation.json). Per-scenario cross-layer reconciliation for all semantic, judge, disconnect, stream and historical cases remains partial; existing component evidence is retained in [accounting verification](accounting-verification.json).
- GitHub CLI has no authenticated session. Push the validated commit with Git credentials if available; if the CLI remains unauthenticated, the developer must authenticate before opening the requested draft PR. Do not merge.
- The performance workflow skips mock HTTP and k6 execution on this closeout branch and on `release/v1.0-rc`. Its deterministic tooling tests and manifest check remain enabled.

Performance qualification is deferred: developer measures manually. Do not run k6, paired or scalability workloads. The release workflow skips those workloads and retains deterministic tooling tests and manifest validation.

## Resume commands

Run from the repository root in Bash or PowerShell:

```sh
docker compose -p gateway-rc-deps --env-file .env.example up -d --wait postgres redis redis-cache
docker compose -p gateway-rc-deps --env-file .env.example exec -T postgres createdb -U gateway gateway_test
uv run --directory backend --frozen pytest --no-cov tests/test_limits_failures.py tests/test_redis_performance.py tests/test_redis_batch.py tests/test_budget_outbox.py
```

Create `gateway_test` only when initializing a fresh disposable database. To repeat the targeted default-timeout diagnostic, run `uv run --directory backend --frozen python -m scripts.qualify_hardening --requests 1 --admission-diagnostics --output eval/reports/hardening/closeout-redis-probe.json`. Full local validation follows the [CI](../../../../.github/workflows/ci.yml), [Dashboard](../../../../.github/workflows/dashboard.yml), and deterministic tooling steps of the [Performance smoke](../../../../.github/workflows/performance.yml) workflows.
