# Phase 12B closeout status

## Phase 12B.2 resume checklist

- [x] Confirmed CI, Dashboard and Performance smoke succeeded for `396c42508f4eb89a0f52c54ff1a4f7edd7a4c58b` via the GitHub Actions API.
- [x] Fetched remote branches and tags. Both `main` and `phase12a-system-hardening` still point to `bd9ba23033d9ff5f9f6ea6444c7ba0b3187779de`. No reviewed Phase 12A.2 revision was located.
- [x] Classified the first no-repeat exact-cache baseline. Of 1,000 requests, 373 received `budget_unavailable` and 497 received `redis_unavailable`, with zero policy rejections and 45,059 acquire commands.
- [x] Reproduced a rebuild cancellation leaving an owned Redis lease without cleanup. Added owner-checked release and regression cases for cancellation and a successor lease.
- [x] Added monotonic duration and UTC continuity checks with a five-second sample journal and recoverable partial k6 files.
- [ ] Current milestone: run the focused suite against isolated PostgreSQL and Redis, then verify the journal with a short topology B arrival diagnostic.
- [ ] Diagnose remaining Redis timeout and settlement failures, qualify arrival and soak on a stable host, then rerun the exact-cache, comparative and dashboard pairs.
- [ ] Run full final Linux and dashboard validation, regenerate measured reports, and verify hosted status for the pushed closeout SHA.

The Phase 12B.2 preflight is in `raw/closeout-environment.json`. It was taken in the OneDrive checkout with 18 logical CPUs, 2.62 GiB of available host RAM, 7% sampled background CPU and a 7.47 GiB Docker VM limit. Diagnostics remain provisional. The legacy measurements retain their original source revisions.

## Completed

- Provisional baseline recorded: `bd9ba23033d9ff5f9f6ea6444c7ba0b3187779de`.
- Branch `phase12b-performance-scalability` contains the benchmark framework, deterministic workloads, measurement aggregation, charts, runbook and qualification evidence.
- Host preflight and topology B/C measurements recorded. The host is a OneDrive checkout with limited available RAM and high background CPU during some trials; these caveats remain attached to the evidence.
- Gateway overhead, exact cache, experimental semantic cache, routing, cascade, comparative 1,000-request, load, replica, dashboard, database and fault-injection experiments have saved artifacts. Invalid and failed trials remain preserved.
- Corrected database fixtures at 10k, 100k and 1M request rows across 50 synthetic tenants match raw and rollup aggregate totals.
- Dependency fault matrix and sustained traffic runs cover provider outage/rate limiting/slow response, both Redis roles, PostgreSQL and replica stop/recovery.
- Soak clock audit identifies the host sleep/wall-clock discontinuity and the insufficient resource sampler. The run is marked partial, not a continuous soak qualification.
- Backend suite: 2,224 passed, 8 skipped; runtime coverage 99.54%. Combined runtime and offline coverage: 9,531/9,532 = 99.989509%, above the existing 99.9808% gate.
- Ruff, format check, strict mypy, OpenAPI drift, frontend lint/typecheck/unit tests/build/bundle scan, Playwright and accessibility paths passed locally.
- Benchmark tooling CI smoke passed; final aggregate JSON and 21 chart panels were generated.

## Current milestone

Final report reconciliation, focused revalidation, commit and branch push. Do not merge to `main`: the Phase 12A.2 reviewed baseline is still unavailable, and several performance criteria are partial or failed.

## Remaining commands

1. Run the focused benchmark tooling test, static checks and `git diff --check` after report edits.
2. Regenerate aggregates and charts from the preserved raw evidence.
3. Commit all report, tooling and documentation changes; confirm raw evidence remains gitignored and present locally.
4. Push `phase12b-performance-scalability` and check hosted CI on the exact pushed SHA. If GitHub authentication prevents this, record that blocker instead of claiming CI passed.
5. Keep the qualification provisional and complete the outstanding Phase 12C real-model work separately.

## Saved evidence

- This directory contains methodology, qualification, environment, manifest, aggregate scenario JSON and chart output.
- `raw/` contains detailed HTTP, k6, resource, fault, database, dashboard and validation logs. Large raw files remain local/ignored where configured.
- `docs/performance-runbook.md` contains Bash and PowerShell reproduction commands.
- `resume.md` contains an additional concise continuation note.

## Unresolved qualification issues

- Hardening approval and a reviewed Phase 12A.2 checkpoint are not confirmed.
- Exact-cache and full comparative feature matrices lack five all-success paired trials.
- At 100 offered rps the load generator dropped iterations; the soak wall clock is discontinuous and resource trend sampling is incomplete.
- Horizontal scaling is sublinear under the measured shared-host topology.
- Semantic cache held-out false-hit rate remains 2.08% against a <=1% target. Serving stays disabled.
- Dashboard readers measurably increase proxy latency in the paired runs.
- Final hosted CI status requires checking the pushed final revision.
