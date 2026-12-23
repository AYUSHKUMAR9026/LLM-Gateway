# Paste-ready Phase 12B continuation

This is the earlier Phase 12B handoff. Use the [Phase 12B.2 progress checklist](progress.md)
and [qualification report](qualification.md) for current results and remaining work.

Resume Phase 12B of LLM Gateway on `phase12b-performance-scalability` in
`C:\Users\Ayush Kumar\OneDrive\Desktop\LLM Gateway`. Do not restart the phase or merge into
`main`. The exact provisional hardening baseline is
`bd9ba23033d9ff5f9f6ea6444c7ba0b3187779de`. Baseline CI and Dashboard passed. No approved Phase
12A.2 revision or checkpoint was found. Keep qualification provisional and do not bypass
the outstanding accounting findings. Keep production settings, validation gates, and
provider boundaries intact. Use isolated synthetic fixtures and deterministic mock providers.

Read [progress](progress.md), the [qualification draft](qualification.md), the
[frozen protocol](methodology.md), and the [Bash and PowerShell runbook](../../../../docs/performance-runbook.md).
Inspect the working tree, branch, container status, queued jobs, and saved artifacts before
launching any measurements. The existing artifacts and scripts are the starting point.

## Work already completed

- The benchmark tooling, deterministic 1,000-request manifest, Compose isolation,
  k6 profiles, lightweight CI workflow, and report and chart generator are on the branch.
  Application code and production defaults stayed at the hardening baseline.
- k6 smoke, baseline, 15/30/60/100 rps arrival windows, ramp, stress, and spike ran. At
  60 offered rps the 30-second window achieved 59.78 rps with 144 ms p95 and 0 failures.
  At 100 offered rps p95 was 1,315 ms and k6 dropped 139 iterations. The first ramp
  left 96 active reservations at the first drain sample. A repeat left zero after
  drain and still missed the p95 target at 916 ms. Preserve both runs.
- The cold exact-cache and 1,000-request comparative matrices, routing HTTP,
  cascade HTTP, replica comparison, replica stop, and paired dashboard endpoint
  tests ran. The core direct-versus-gateway sweep saved 154 of 300 windows before
  a report replacement permission error. Its raw log and interrupted snapshot are
  retained. Low-concurrency overhead already has five all-success pairs for the
  0 and 50 ms mock delays. Redis and budget failures prevented a qualified
  five-pair cache or mixed configuration comparison.
- In the first no-repeat cache control window, 870 of 1,000 requests failed and
  45,059 Redis budget-lock acquisition commands were observed. An all-success
  window with the same workload used 105. Keep this as a diagnostic finding
  without asserting the root cause or changing the timeout. Experimental semantic
  serving remains separate and disabled by default. The prior frozen holdout had
  3 false hits in 144 hard-negative pairs, above the 1% target.
- One and two replicas were measured using shared PostgreSQL and Redis. The
  closed-loop rps measurements were 92.25/115.59 with increased CPU affinity and
  107.79/111.44 with fixed total affinity. During replica stop, 150/300 requests
  succeeded while the stopped backend remained in rotation. After removal, 300/300
  succeeded. These are bounded windows, not a sustainable capacity claim.
- The last verified intermediate hosted run at `21ffa503da86db87a24e20356ff5770367416a6d`
  passed CI, combined coverage, Dashboard, and Performance smoke. CI attempt one
  failed a Python 3.11 timing-sensitive routing test. The same-SHA retry passed
  without changes to the test or router deadline. Verify the exact final revision separately.

## Check the running queue first

At handoff on December 20, 2026 at 19:29 IST, the 30-minute k6 soak at 60 offered
rps had run about 24 minutes in container `gateway-phase12b-perf-run-66a744234a8d`.
The existing sampler writes `raw/load/soak-docker-stats.jsonl`. The PowerShell
jobs below were already launched and can finish without another invocation. They
wait for the preceding job to exit. PIDs are observations from the original session.
Verify the processes and their logs before relying on a PID or restarting a step.

| PID | Queued work |
| ---: | --- |
| 14232 | Finish the soak and write its k6 summary, samples, and accounting |
| 13956 | Corrected 10k/100k/1M database fixtures, reservation diagnostics, semantic development split, isolated routing timings, dependency fault harness, local backend and coverage runs, frontend checks |
| 34612 | Isolated dashboard Compose build and local Playwright/accessibility |
| 34484 | Admission-priming probe, profiling diagnostic, and first aggregate publication |
| 19744 | Missing 50 ms and 300 ms overhead cases, followed by aggregate and chart regeneration |

Raw evidence and execution logs are under `backend/eval/reports/performance/raw/`
and are Git-ignored. This directory is required for report reproduction. If a
queued job stopped, resume the missing steps from the runbook with a distinct
output filename. Never overwrite earlier, failed, or incomplete evidence.

## Remaining work

1. Verify the actual soak duration and collect its 5-second resource series,
   minute-level throughput and tail latency, Docker memory and CPU samples,
   usage drops, queue growth, and reservation state. Apply the frozen targets.
   Report the highest tested sustainable rate only when its sustained result
   supports the claim. If 60 rps fails, preserve that result and run a controlled
   sustained lower-rate confirmation if feasible.
2. Confirm the overhead recovery completes the missing case matrix. The original
   interrupted JSON, raw windows, and log must remain. Publish case-level revision
   provenance from the original and retry reports. Use five all-success pairs for
   latency claims and preserve other valid outcomes as failure/throughput evidence.
3. Verify the corrected 10k/100k/1M PostgreSQL runs use 50 tenants and real HTTP.
   Check the API responses, source versus rollup totals, query plans, rollup
   execution times, and the original failure logs. The initial synthetic audit
   actor type was invalid and returned HTTP 500. The corrected fixture uses the
   supported `token` actor type. Investigate remaining errors before claiming a pass.
4. Collect the 10,000-decision routing microbenchmark, the experimental semantic
   development diagnostics, the admission-priming and profiler results, and the
   paced provider/Redis/PostgreSQL fault run. Confirm each actually executed and
   reconcile its outcomes with the prior HTTP and replica evidence. If the
   hardening harness stops on a prerequisite assertion, retain its evidence and
   identify the blocked fault cases. Keep real-model accuracy, provider billing,
   and quality claims for Phase 12C.
5. Check for unresolved gaps in budget reconciliation, tenant isolation, rate
   limits, generation propagation, and rollup coordination under scale. Preserve
   initial outstanding reservations and later drain results separately. If
   a required subtest lacks trustworthy evidence, either run it using the existing
   isolated harness or mark it PARTIAL, FAIL, or NOT RUN. A subsequent clean run
   does not erase an earlier failure. Do not treat the closed-loop replica rates as
   sustainable rates.
6. Publish reports once the raw inputs are stable. From the root, in either shell:

   ```text
   uv run --directory backend --frozen python -m scripts.performance_report
   ```

   Verify the aggregate JSON, `charts.html`, and the raw SHA-256 artifact manifest.
   Update the qualification report and all 18 acceptance statuses. Record changes
   in the measured revision and each remaining limitation. Only claim numbers
   supported by saved artifacts.
7. Verify full local validation logs in `raw/validation/`, including backend
   tests, Python lint/format/strict typing, OpenAPI drift, migrations and fault
   checks, offline training and combined coverage, frontend lint/typecheck/unit,
   production build and bundle scan, and Playwright/accessibility. Retry only
   after diagnosing a failure. Preserve all existing coverage gates.
8. Commit and push the evidence and final report on the Phase 12B branch. Verify
   hosted CI, Dashboard, and Performance smoke for that exact final SHA. Report
   actual test counts, coverage, branch and clean/dirty status, the reproduction
   commands, remaining blockers, and a section titled “Defensible Engineering
   Metrics.” Leave the branch awaiting review. Phase 12C remains responsible
   for controlled real-model cost and quality evaluation and final release.
