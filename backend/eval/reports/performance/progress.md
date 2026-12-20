# Phase 12B progress

Provisional baseline `bd9ba23033d9ff5f9f6ea6444c7ba0b3187779de`.

| Milestone | State |
| --- | --- |
| Baseline and existing evidence inventory | Complete, approved Phase 12A.2 revision unavailable |
| Frozen methodology and workload generator | Complete |
| Isolated mock HTTP, resource and load tooling | Implemented and pushed |
| Initial load matrix and throughput sweep | Complete on `1920d1d`, with saturation and a reservation finding |
| Replica and dashboard diagnostics | Completed on `1aad8f4` |
| Cold exact cache matrix | Completed on `1aad8f4`; no profile reached five all-success pairs |
| Comparative, gateway-overhead, routing and cascade matrices | Comparative running on `1aad8f4`; remaining matrices queued |
| 30-minute soak and ramp reconciliation repeat | Queued behind the HTTP matrices |
| Corrected database fixture, experimental dev split and dependency recovery | Queued behind the soak |
| Full validation and exact revision CI | Runtime, combined coverage, Dashboard and Performance smoke green at `cf13072`; closeout pending |

Docker Desktop restarted and Compose project `gateway-phase12b` has separate PostgreSQL, admission Redis, and cache Redis instances on loopback ports 18532, 18579, and 18580. No profile changes were applied to the developer stack.

## Resume

1. Use the [runbook](../../../../docs/performance-runbook.md) to inspect or recreate the isolated Compose project.
2. Check `raw/load/` and `raw/*.log` before repeating a measurement. The host probe is under
   `raw/probe/`, the initial Compose diagnostics under `raw/probe-b/`, and timed runs under `raw/`.
3. Preserve the initial database-run logs. The synthetic audit rows used an actor type outside the
   API schema and made the audit endpoint return 500. Rerun all three sizes with the corrected fixture.
4. Keep the primary HTTP suites on a single measurement revision. Use a separate output path for a retry.
5. Follow up the ramp reservation result, run the 30-minute soak and evaluate the predeclared targets.
6. Publish aggregate JSON and charts with `uv run --directory backend --frozen python -m scripts.performance_report`.
7. Run full validation, push the evidence commit, and verify hosted checks for that exact revision.

The initial 60 rps trial met the short-window latency and failure thresholds. The 100 rps trial saturated
and dropped iterations. The ramp left 96 active reservations at the first drainage sample. An approved
Phase 12A.2 checkpoint, full outage accounting reconciliation, and production qualification remain open.
