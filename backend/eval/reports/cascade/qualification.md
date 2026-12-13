# Phase 9 qualification

Quality evaluation is not a correctness guarantee. These measurements use mocks
and fabricated, verifier-labelled fixture outputs. Real-provider cascade quality
and judge measurements are **PENDING**. No real-provider calls were made.

Implementation and correctness checks passed. Performance qualification has one
exception: the final 10% escalation trial was **invalid** after 37 measured Redis
error-counter increments and five blocked escalations (15/200 escalated, 7.5%).
All 40 paired accept/monitor trials and the final 30%/60% escalation trials were
valid. The invalid trial is retained and excluded from successful-performance
conclusions; the earlier warmed 10% trial remains separate evidence. No universal
latency or default-timeout reliability guarantee follows from these runs.

The implementation adds deterministic evaluation, non-streaming `auto` cascades,
atomic incremental admission, complete step billing, optional budgeted judging,
bounded post-hoc monitoring, admin controls/statistics, strict cache profiles and
protected offline evaluation. See the [runbook](../../../../docs/cascade-runbook.md)
for configuration and exact bash/PowerShell commands.

## Acceptance evidence

| Requirement | Evidence |
| --- | --- |
| Non-streaming cascades, deadline/cap, hard/soft accounting | Scripted runtime tests cover accept, reject, multiple tiers, retries/failure fallbacks within steps, pre/post-top-up deadline checks, blocked admission and settlement |
| Streaming/tools/shadow/control skips | Runtime tests verify headers, provider call counts, decisions and streaming post-hoc monitoring |
| Atomic admission/concurrency | Concurrent TPM/RPM/budget top-up tests and 60 concurrent scripted cascades verify no leaked reservations, reconciled totals and durable rows |
| Cache correctness | Policy/hint/profile isolation; final producer provenance; final-only storage; cache hits skip evaluation; judge-rejected, uncertain and evaluator-error answers stay uncached |
| Evaluator safety | Narrow input type and AST import/data-boundary tests; no verifier specs; whitelisted arithmetic; model Python parsed only; bounded input/schema work; fail-open exception counter |
| Optional judge | Default off; seeded sampling/uncertain selection; strict parser, untrusted-data envelope/injection fixture, timeout/malformed/cancellation recovery, rate/budget accounting and no cache |
| Monitoring | Bounded queue, drop counter, log preservation, shutdown cancellation, explicit/cascade-off/streamed/empty response cases |
| Schema/admin | Reversible migration round trip, tenant/auth cache eviction, validation and aggregate endpoint tests |
| Offline tools | Fabricated fixtures, DEV review followed by one protected TEST; fingerprint/split protection and no-leakage tests; paced/resumable judge collector tested without real calls |
| Performance | Same-session paired mock measurements and CPU distributions below; raw samples retained; accept-path admission Redis count unchanged |
| Earlier behavior/checks/coverage/hosted CI | Final verification results below |

The tests validate these behaviors under the scripted cases. They do not establish
answer correctness, production worst-case latency, or universal provider behavior.

## Design decisions to review

- Cache profiles are strict, including effective routing policy/raw hint,
  evaluator and cascade acceptance versions, judge configuration, escalation cap
  and adaptive flag. No profile claims to be weaker than another. Namespace v3
  makes earlier exact entries unreachable.
- Only final deterministic-accepted answers without a judge rejection or evaluator
  error enter evaluated cache storage. A rejected/uncertain answer can still be
  served after a blocked escalation or final step, but remains uncached.
- Already-highest-tier eligible requests are evaluated inline to keep the
  evaluated cache namespace honest, although no quality escalation can occur.
  Other non-cascaded responses use the bounded monitoring queue.
- JSON Schema validation supports a bounded safe subset. References, patterns and
  combinators are skipped rather than fetched or interpreted without a bound.
- Explicit caps at most 128 tokens make `finish_reason=length` neutral. Prompt
  heuristics are English-oriented and deliberately skip ambiguous constraints.
- A judge is fallible and its untrusted-data envelope is not an injection-proof
  guarantee. Enabling it sends the prompt and answer to that provider. Failed or
  malformed judging accepts the existing candidate; deterministic hard failures
  remain failures. Judge defaults off.
- `request_logs.cost` includes discarded generations and judge charges. Response
  usage describes only the served answer. Judge costs are settled separately;
  recovery recognizes their IDs to prevent duplicate charging.
- Online savings estimates use configured highest-tier notional prices and the
  served answer's tokens. They are not a measured counterfactual. Failed upstream
  attempts without reported usage cannot be billed from unknown token counts.
- Adaptive bypass is process-local, bounded and inert by default. Monitoring
  queues and local EWMA state are not durable across process restarts.

## Pending developer work

Investigate default-timeout Redis reliability in the local benchmark environment
before claiming that all escalation rates are qualified. The retained final 10%
trial remains invalid; earlier valid observations do not erase that result.

Complete Phase 8 real collection separately, run DEV evaluation, freeze the
selection, then evaluate TEST once using the runbook. Real judge collection is
optional: inspect the dry run first, use free-tier pacing/caps, and review provider
privacy. The committed dry run proposes five calls, 1,627 estimated tokens and
at least 150 seconds; it made zero calls. Larger real-model jobs were not run.

Observability, dashboard and system benchmarking remain phases 10–12. Streaming
cascades, generated-code execution, learned evaluators and human review UI remain
out of scope.

## Final qualification environment

The final benchmark used an isolated temporary PostgreSQL database on the same
Docker network because Windows blocked the original database's published host
port. The existing PostgreSQL data volume was not used. Both compared revisions
used this same database service, native container storage and default timeouts.
All 138 application/script Python files in the benchmark container matched the
workspace after normalizing line endings.

A fresh-database attempt stopped before HTTP measurement because the vector
extension had not yet been enabled. Its CPU-only artifact is retained as
[startup attempt](benchmark-startup-failed.json.gz); it is excluded from the final
tables. The extension was enabled before the complete final benchmark. The
runbook now includes that initialization command.

<!-- Generated final verification, benchmark and fixture tables follow. -->

## Final verification

Qualified application source: `4a0e069c49de68e586525a0c19f7e40a298d1ac8`. Branch `phase9-quality-cascade` pushed to origin.

Ruff check/format and strict mypy passed. Native Linux local full tests: **2086 passed, 5 skipped**, 462.00 seconds. Coverage: **99.98736%**; all new quality/admin/offline modules exceed 90% (see coverage JSON). The five skipped tests are manual CPU-model, ONNX and model-evaluation checks.

Hosted CI: [success](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/49003958082) on the qualified source, including Python 3.11/3.12/3.13, Compose, offline routing and combined coverage.

Raw local evidence: [test output](linux-final-tests.txt), [JUnit](linux-final-tests.xml), [coverage](coverage-final.json), [verification metadata](verification.json). The earlier Windows full run had two failures (schema inventory and socket timing); both were fixed and their targeted cases plus the complete native Linux suite pass. No final complete Windows rerun is claimed.

## Benchmark method and raw artifacts

Final session: `2026-12-13T10:17:44.157181+00:00` to `2026-12-13T10:23:06.952231+00:00`, Topology A, `Linux-6.6.87.2-microsoft-standard-WSL2-x86_64-with-glibc2.36`. Phase 8 baseline `7ddb423` versus application `4a0e069c49de68e586525a0c19f7e40a298d1ac8`. One API worker, native container filesystem, default request/Redis timeouts, mock providers only, no simultaneous local tests or load. Five alternating pairs per case, 200 measured requests at concurrency 20 per trial. Cache bypassed. Validity is reported per trial; invalid observations are retained and excluded from successful-performance conclusions.

Raw artifacts: [final benchmark JSON.gz](benchmark.json.gz), [initial benchmark JSON.gz](benchmark-initial.json.gz), [warmed escalation rerun JSON.gz](escalation-warmed.json.gz). Each gzip decompresses to ordinary JSON with individual samples, readiness probes, per-request Redis attribution, drop counters and validity flags. The initial escalation samples were invalid because reservation accounting was still unhealthy after startup; they are retained and excluded from conclusions. The harness now requires successful accounting probes before measurement and checks error-counter deltas. Default timeouts were not changed. A final application cache correctness fix justified the final full rerun; prior observations remain available.

### Evaluator latency (microseconds)

10,000 varied responses per length, 14 archetypes. Totals exclude per-stage instrumentation; an independent 10,000-response pass measures stages. Shared preparation is shown separately. Stage clocks/bookkeeping are included and no timer overhead is subtracted. Responses are truncated or whitespace-padded to the indicated length; meaningful content in arithmetic/empty/code cases can be shorter. Percentile-bootstrap intervals use 200 resamples, seed 42. These mixture distributions are not worst-case bounds.

| Maximum characters | n | Mean | p50 | p95 | p99 | Mean 95% CI | p95 95% CI |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 100 | 10000 | 173.45 | 74.21 | 907.27 | 1431.70 | [164.00, 183.38] | [879.15, 934.53] |
| 1000 | 10000 | 357.36 | 205.15 | 1301.31 | 2452.51 | [345.89, 370.95] | [1245.97, 1369.88] |
| 20000 | 10000 | 2999.46 | 2232.60 | 7229.18 | 12978.25 | [2956.25, 3049.03] | [7064.26, 7477.89] |

Raw JSON also includes bootstrap intervals for p50 and p99.

| Maximum characters | Stage | Mean µs | p50 µs | p95 µs | p99 µs |
| --- | --- | --- | --- | --- | --- |
| 100 | prepare | 2.17 | 1.59 | 3.10 | 5.37 |
| 100 | empty | 1.11 | 0.95 | 1.73 | 2.71 |
| 100 | truncation | 1.56 | 1.15 | 2.10 | 3.45 |
| 100 | degeneration | 9.54 | 7.13 | 12.89 | 25.65 |
| 100 | language | 37.19 | 25.94 | 50.66 | 106.29 |
| 100 | refusal | 3.12 | 2.42 | 5.28 | 10.41 |
| 100 | structured | 77.97 | 2.65 | 778.47 | 1173.99 |
| 100 | constraints | 7.44 | 5.75 | 11.49 | 23.27 |
| 100 | task | 10.46 | 7.29 | 24.86 | 43.48 |
| 100 | arithmetic | 4.04 | 0.94 | 30.35 | 52.52 |
| 100 | plausibility | 4.23 | 3.23 | 6.05 | 11.51 |
| 1000 | prepare | 4.35 | 2.96 | 5.76 | 9.63 |
| 1000 | empty | 3.71 | 2.58 | 5.95 | 34.75 |
| 1000 | truncation | 2.89 | 2.04 | 4.03 | 6.54 |
| 1000 | degeneration | 75.62 | 63.26 | 122.94 | 216.48 |
| 1000 | language | 136.90 | 80.22 | 247.50 | 473.23 |
| 1000 | refusal | 12.65 | 10.21 | 34.32 | 52.47 |
| 1000 | structured | 141.41 | 4.81 | 1417.18 | 2050.76 |
| 1000 | constraints | 13.30 | 10.07 | 24.67 | 48.87 |
| 1000 | task | 29.21 | 13.69 | 83.08 | 114.98 |
| 1000 | arithmetic | 8.08 | 1.61 | 58.78 | 89.23 |
| 1000 | plausibility | 9.67 | 6.38 | 15.28 | 36.58 |
| 20000 | prepare | 3.82 | 2.88 | 5.53 | 9.26 |
| 20000 | empty | 26.56 | 14.25 | 57.45 | 122.62 |
| 20000 | truncation | 2.43 | 1.69 | 4.01 | 11.64 |
| 20000 | degeneration | 838.09 | 726.45 | 1440.51 | 2857.94 |
| 20000 | language | 942.42 | 501.76 | 2592.26 | 4287.19 |
| 20000 | refusal | 109.24 | 83.34 | 356.99 | 560.92 |
| 20000 | structured | 142.83 | 4.87 | 1465.40 | 2189.86 |
| 20000 | constraints | 20.09 | 9.38 | 99.03 | 144.63 |
| 20000 | task | 89.60 | 17.20 | 797.03 | 1122.61 |
| 20000 | arithmetic | 7.04 | 1.14 | 64.95 | 98.75 |
| 20000 | plausibility | 27.84 | 14.35 | 78.22 | 135.57 |

### Accept path and monitoring

Latency/throughput columns are means of five trial statistics. Difference intervals use Student t on the five paired mean differences (df=4). `monitor_only` compares this build against itself, monitoring off versus 100%; other baselines are Phase 8. Cascade-off includes default monitoring. Redis counts are admission calls attributed by existing diagnostics; they exclude health probes and monitoring work does not add admission calls.

| Case | Side | Mean ms | p50 ms | p95 ms | Requests/s | Redis calls/request | Valid trials |
| --- | --- | --- | --- | --- | --- | --- | --- |
| off | baseline | 47.17 | 38.92 | 102.78 | 401.45 | 2.00 | 5/5 |
| off | current | 52.70 | 45.16 | 112.84 | 371.28 | 2.00 | 5/5 |
| shadow | baseline | 53.36 | 46.41 | 112.98 | 359.33 | 2.00 | 5/5 |
| shadow | current | 48.88 | 40.46 | 103.07 | 388.25 | 2.00 | 5/5 |
| on | baseline | 47.69 | 37.99 | 113.90 | 397.41 | 2.00 | 5/5 |
| on | current | 45.61 | 40.45 | 88.33 | 443.00 | 2.00 | 5/5 |
| monitor_only | baseline | 46.31 | 35.92 | 115.46 | 422.07 | 2.00 | 5/5 |
| monitor_only | current | 43.27 | 34.66 | 104.23 | 457.45 | 2.00 | 5/5 |

| Case | Mean paired difference ms | 95% CI ms |
| --- | --- | --- |
| off | 5.53 | [-12.99, 24.05] |
| shadow | -4.48 | [-19.98, 11.02] |
| on | -2.08 | [-24.42, 20.26] |
| monitor_only | -3.04 | [-11.42, 5.34] |

Intervals describe this machine/session only. Wide intervals cannot establish a universal small-overhead bound; negative estimates do not establish a speedup. All accept trials retain the baseline two admission Redis calls. All 40 paired trials were valid, with zero measured Redis errors and zero monitoring queue drops. Startup errors remain in the raw counters; validity uses measured counter deltas. All validity diagnostics are retained in raw JSON.

### Escalation

Distinct mock tier latencies: small 5 ms, medium 15 ms, powerful 40 ms. Notional per-million token prices are 1 for small and 4 for medium/powerful. Each rate has a same-session cheap-only control with alternating order. Added wall latency pairs the same logical request index and includes scheduling/queue noise; provider-only added latency and top-up wait are separate. One trial per rate, 200 requests, so no five-pair inference is claimed for this section.

| Target/observed rate | Escalated n | Added wall p50/p95/p99 ms | Added provider p50/p95 ms | Top-up wait mean/p95 ms | Redis calls/request | Top-up calls | Cost / highest baseline | Notional saving | Valid |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 10.0%/7.5% | 15 | 22.19/91.64/91.64 | 17.47/26.81 | 8.41/25.76 | 1.81 | 17 | 0.00078000 / 0.002400 | 67.5% | False |
| 30.0%/30.0% | 60 | 25.29/42.67/49.52 | 16.22/23.09 | 5.28/17.47 | 2.30 | 60 | 0.00132000 / 0.002400 | 45.0% | True |
| 60.0%/60.0% | 120 | 12.53/68.49/70.94 | 15.93/18.05 | 5.31/13.21 | 2.60 | 120 | 0.00204000 / 0.002400 | 15.0% | True |

The final 10% trial was invalid: 37 measured Redis error-counter increments, five blocked escalations, observed 7.5% escalation and 17 top-up calls. It does not qualify the intended 10% mix. Its cheap-only control was valid; both 30% and 60% trials and their controls were valid with zero measured Redis errors. The earlier warmed rerun separately achieved valid 10%, 30% and 60% mixes; it is retained without substituting its numbers into this final-session table. No rerun was made to improve these results.

Savings are configured mock prices, not real-provider savings. The highest baseline uses actual final-answer tokens at its configured price; generation totals include discarded cheap attempts. At higher escalation rates a cascade can cost more than a single stronger attempt under other price/length ratios.

## Offline fixture evaluation

DEV was reviewed before one protected TEST invocation, using frozen rules routing and one maximum escalation. Reports: [DEV](dev.json), [TEST](test.json), [selection](selection.json), [TEST receipt](test-receipt.json), [judge dry run](judge-dry-run.json). Dataset: 80 original generated prompts with Phase 8 protected group/split membership (40 train, 16 DEV, 24 TEST); 240 fabricated tier outputs. No real model outputs or real quality claims. Per-category strategy/detection tables and relative-quality bootstrap intervals are in JSON.

| Split | Strategy | Passes/n | Pass rate (Wilson 95% CI) | Cost/highest | Escalation rate |
| --- | --- | --- | --- | --- | --- |
| DEV | always_highest | 16/16 | 100.0% [80.6, 100.0] | 1.000 | 0.0% |
| DEV | always_lowest | 8/16 | 50.0% [28.0, 72.0] | 0.333 | 0.0% |
| DEV | routing_only | 13/16 | 81.2% [57.0, 93.4] | 0.521 | 0.0% |
| DEV | oracle | 16/16 | 100.0% [80.6, 100.0] | 0.521 | 0.0% |
| DEV | cascade_only | 10/16 | 62.5% [38.6, 81.5] | 0.417 | 12.5% |
| DEV | routing_plus_cascade | 13/16 | 81.2% [57.0, 93.4] | 0.521 | 0.0% |
| TEST | always_highest | 24/24 | 100.0% [86.2, 100.0] | 1.000 | 0.0% |
| TEST | always_lowest | 6/24 | 25.0% [12.0, 44.9] | 0.333 | 0.0% |
| TEST | routing_only | 15/24 | 62.5% [42.7, 78.8] | 0.556 | 0.0% |
| TEST | oracle | 24/24 | 100.0% [86.2, 100.0] | 0.625 | 0.0% |
| TEST | cascade_only | 13/24 | 54.2% [35.1, 72.1] | 0.556 | 33.3% |
| TEST | routing_plus_cascade | 16/24 | 66.7% [46.7, 82.0] | 0.611 | 8.3% |

| Split | Failure type | Bad n | Caught n | Recall (Wilson 95% CI) | Wrong answers missed | False rejects/passed |
| --- | --- | --- | --- | --- | --- | --- |
| DEV | overall | 9 | 2 | 22.2% [6.3, 54.7] | 77.8% | 0/23 |
| DEV | format_or_degeneration | 7 | 2 | 28.6% [8.2, 64.1] | 71.4% | 0/0 |
| DEV | well_formed_wrong | 2 | 0 | 0.0% [0.0, 65.8] | 100.0% | 0/0 |
| TEST | overall | 22 | 8 | 36.4% [19.7, 57.0] | 63.6% | 0/26 |
| TEST | format_or_degeneration | 19 | 8 | 42.1% [23.1, 63.7] | 57.9% | 0/0 |
| TEST | well_formed_wrong | 3 | 0 | 0.0% [0.0, 56.1] | 100.0% | 0/0 |

False rejection was 0/23 verifier-passed cheaper outputs on DEV (Wilson 95% upper bound 14.3%) and 0/26 on TEST (upper bound 12.9%). Deterministic checks missed **100% of well-formed wrong outputs** in these tiny fixtures (2 DEV, 3 TEST). Failure-type labels are independent of evaluator predictions. Even format/degeneration failures can be missed when the prompt gives no confident check or a sample falls below a high threshold. Do not tune on the protected TEST report.
