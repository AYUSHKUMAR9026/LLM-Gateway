# Phase 12B closeout status

## Phase 12B.2 resume checklist

- [x] Confirmed CI, Dashboard and Performance smoke succeeded for `396c42508f4eb89a0f52c54ff1a4f7edd7a4c58b` via the GitHub Actions API.
- [x] Fetched remote branches and tags. Both `main` and `phase12a-system-hardening` still point to `bd9ba23033d9ff5f9f6ea6444c7ba0b3187779de`. No reviewed Phase 12A.2 revision was located.
- [x] Classified the first no-repeat exact-cache baseline. Of 1,000 requests, 373 received `budget_unavailable` and 497 received `redis_unavailable`, with zero policy rejections and 45,059 acquire commands.
- [x] Reproduced a rebuild cancellation leaving an owned Redis lease without cleanup. Added owner-checked release and regression cases for cancellation and a successor lease.
- [x] Added monotonic duration and UTC continuity checks with a five-second sample journal and recoverable partial k6 files.
- [x] Focused Windows regression batch passed 67 tests with isolated PostgreSQL and both Redis endpoints set. The subsequent cleanup-failure and interruption tests still need a focused run on the final revision.
- [x] Both 20 rps diagnostics had complete journal coverage, no failures and zero reservations after flush. Fresh-fixture arrival sweep passed the short-window thresholds through 70 rps and failed the latency target at 80 rps.
- [x] Ten-minute 70 rps repeat passed the basic-profile targets on this host. It recorded 42,000 requests, 143 ms p95, 248 ms p99, one unexpected failure and zero reservations after flush.
- [x] Supported-mode smoke passed 12/12 with three escalations after configuring the scripted truncation case to respect the evaluator cap and the bounded cascade length. The two earlier failed smoke reports remain in raw evidence.
- [x] Linux Python 3.12 strict mypy checked 244 source files and the focused Linux suite passed 69 tests. A later JavaScript-only fixture revision ensured repeat prompts use the same tenant in the short arrival window.
- [x] The corrected supported pre-soak trial completed 601/601 requests at 161 ms p95, with 376 exact hits, 37 escalations and zero reservations after flush.
- [x] Preserved the second interrupted soak at 905 monotonic seconds. Its UTC clock jumped by about 1,181 seconds across three gaps. The resource journal and partial events remain in `raw/load/closeout-supported-soak-20.*`.
- [x] Ran the existing reaper in the interrupted benchmark's synthetic Redis namespace. It cleared one expired budget hold; no rate hold remained.
- [x] Full local Linux backend validation passed 2,230 tests with 8 skips. The two offline routing tests passed, and the combined coverage gate passed at 9,539 of 9,540 statements. Linux strict mypy, Ruff, formatting, OpenAPI drift, dashboard lint/types/unit/build/bundle scan and Playwright accessibility passed.
- [x] Backend CI, Dashboard and Performance smoke succeeded for `d90a0241da3c0a874d4eab6b9b37565095652e8a`.
- [x] Cold exact cache finished in fresh Compose project `gateway-phase12b2-pairs`. The 0% and 90% rows met five all-success pairs. The 50% and 75% rows retained failures. All records are indexed in `raw/closeout-exact-cache.json`.
- [x] Warm-cache checks at 50% and 90% finished in a separate fixture. The 50% sweep retained three clock-invalid windows. The 90% sweep retained one baseline window with 20 Redis-unavailable responses and zero outstanding holds. Both sweeps remain provisional.
- [x] All six C4 comparative configurations ran, with 49,971 successful transport responses from 50,000 measured requests. Rules, cascade and fully supported met five all-success pairs. The direct and exact-cache pairs fell short.
- [x] Dashboard completed five valid pairs per reader pattern. The continuous Overview result was +75.05 ms mean proxy latency with a 95% interval of +57.91 to +93.03 ms. Normal-cadence windows only covered the first refresh.
- [x] Guarded supported soak on the rebuilt image saved 900.09 monotonic seconds before stopping for a 336.68-second UTC jump. Windows standby is confirmed by the power log. Zero reservations remained after flush. The result stays invalid for continuous soak qualification.
- [ ] Current milestone: finish final Linux runtime, offline and combined coverage checks, regenerate the report bundle and verify hosted CI for the pushed report revision.

The preflight passed 600/600 responses at 159 ms p95 with 275 exact hits,
325 misses, 66 escalations and zero outstanding reservations after flush.
The final soak uses `b1bdc85ca8520c79d9993c4514899e08d7a6570c` and isolated
project `gateway-phase12b2-final-soak`. The journal and partial artifacts use
the stem `raw/load/closeout-final-soak-20`. The application recovery code
also passed hosted CI on `446c221`.

The remaining 30-minute qualification requires an awake host session. The
guarded run and the prior invalid attempts are preserved. The approved
Phase 12A.2 review and unresolved paired availability findings remain open.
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
- The historical soak contained 356 internal and 17 external resource records. The event clock discontinuity invalidates continuous qualification.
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
