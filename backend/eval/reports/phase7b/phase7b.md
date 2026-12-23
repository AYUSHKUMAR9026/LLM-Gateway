# Phase 7B cache lifecycle qualification ? partial

**Final-build paired benchmarks are complete; the few-millisecond overhead target is not established.** All 30 trials are valid, with zero client errors. Hosted CI passes all three Python runtimes and Compose at `7728932`: https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/48799495163. The last completed local full-suite result remains separately qualified below.

Application paired-benchmark revision: `0938cb5376da5123de95ce9acef3f90ce4507d20`; Phase 7A baseline: `040360b`. Both builds were extracted directly from Git archives and measured in the same session on native Linux storage.
Session: 2026-12-11T16:42:29.646779+00:00 to 2026-12-11T16:45:02.986503+00:00 (Topology A).
Propagation, bulk, mixed-workload and held-out results retain their original `6b3a0d4` evidence; they were not rerun or relabeled as final-build measurements.

Exact mode, mock provider, default timeouts; 200 requests at C20 per trial, five alternating pairs.
Latency percentiles pool the 1,000 requests per build/case; throughput divides requests by measured elapsed time.
Intervals use the five paired mean differences (Student t, df=4); positive differences are slower.

| Workload / build | Mean ms | p50 ms | p95 ms | req/s | Request Redis commands | Cache GET | Async writes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| exact-miss / baseline | 35.51 | 31.21 | 77.60 | 528.4 | 3.000 | 1.0 | 1.0 |
| exact-miss / current | 37.72 | 32.98 | 69.23 | 499.2 | 3.000 | 1.0 | 1.0 |
| exact-hit / baseline | 33.93 | 26.08 | 69.43 | 556.4 | 3.000 | 1.0 | 0.0 |
| exact-hit / current | 47.63 | 32.05 | 129.30 | 394.1 | 3.000 | 1.0 | 0.0 |
| cache-off / baseline | 32.05 | 28.53 | 70.00 | 580.5 | 2.000 | 0.0 | 0.0 |
| cache-off / current | 39.53 | 30.13 | 108.93 | 468.8 | 2.000 | 0.0 | 0.0 |

Request Redis commands include admission and after-response accounting. Async cache writes are separate.
No generation or freshness decision performs request-path Redis/Postgres I/O.

| Paired workload | Mean difference ms | 95% interval ms |
| --- | ---: | --- |
| exact-miss | +2.21 | [-13.35, 17.78] |
| exact-hit | +13.70 | [-25.42, 52.82] |
| cache-off | +7.49 | [0.80, 14.17] |

Classifier: p50 11.43 us, p95 22.80 us (2100 short train/dev prompts; final paired session).
All 30 measured latency trials valid: **True** (6,000 requests). Client errors: 0.
The exact-hit +13.70 ms and cache-off +7.49 ms point estimates exceed a few milliseconds. Intervals are wide; cache-off excludes zero in this session. No trial or outlier was discarded.

## Invalidation propagation

The same-instance figure measures **neither the invalidation call duration nor a post-return stale-serving window**. Timing starts after the client receives the invalidation response and ends after a subsequent HTTP miss probe and a separate HTTP process-generation confirmation. It therefore includes two HTTP round trips and their scheduling/processing overhead.

For generation bumps, the local generation map is updated after the database commit and before the invalidation endpoint returns. New requests starting on that instance after the return cannot use older generations: their logical stale-serving window is **0 ms**. Requests already in flight may finish using their captured old vector by design; any later store remains in that old namespace. This guarantee does not turn request-scope physical deletion into a generation barrier.

The bulk table's generation-bump latencies below separately measure the invalidation HTTP call duration. The propagation observations here are retained from revision `6b3a0d4`; this paired-only rerun does not remeasure them.

| Scenario | n | p50 ms | p95 ms | Max ms |
| --- | ---: | ---: | ---: | ---: |
| same-instance | 200 | 6.14 | 10.92 | 19.13 |
| pubsub | 200 | 6.04 | 11.24 | 27.69 |
| ttl-fallback | 200 | 2263.88 | 2291.26 | 2306.53 |

## Bulk invalidation

Seeded 100,000 matching Postgres rows and Redis keys (81.98s setup). Synthetic responses and 384-dimensional vectors; setup uses batches of 1,000.

| Operation | n | Mean ms | p95 ms |
| --- | ---: | ---: | ---: |
| Generation bump before seed | 20 | 16.16 | 34.08 |
| Generation bump with 100,000 entries | 20 | 19.77 | 40.15 |
| Physical Postgres purge | 10 batches | 4303.62 total | — |

Purged 100,000 rows. Physical purge does not delete Redis copies; generations provide correctness.

| Lookup probe | Before mean / p95 ms | After bump mean / p95 ms |
| --- | --- | --- |
| Exact miss | 70.13 / 212.13 | 62.30 / 153.05 |
| Exact hit | 50.46 / 106.19 | 46.79 / 90.22 |

Generation bump executes a fixed upsert, audit insert and publish, with no cache-entry scan; these two cardinalities illustrate that design, rather than proving an asymptotic bound statistically.
Lookup probes are single pre/post trials, not a confidence-qualified paired degradation test.

## Freshness

| Held-out metric | Count / n | Rate | Wilson 95% interval |
| --- | ---: | ---: | --- |
| volatile_recall | 30 / 30 | 100.00% | [88.65%, 100.00%] |
| semi_volatile_recall | 30 / 30 | 100.00% | [88.65%, 100.00%] |
| stable_false_skip_rate | 0 / 30 | 0.00% | [0.00%, 11.35%] |

Evaluated once after train/dev selection. Only 30 prompts/class, with correlated template variants; the point target is met but population recall is not established at 95% confidence.

| Freshness policy | Hits / 200 | Hit rate | Skipped | Repeated volatile hits |
| --- | ---: | ---: | ---: | ---: |
| off | 150 | 75.0% | 0 | 25 |
| standard | 125 | 62.5% | 25 | 0 |
| strict | 100 | 50.0% | 50 | 0 |

Mixed workload: 50% stable exact repeats, 25% unique, 25% repeated volatile/semi-volatile requests. The off control served 25 repeated volatile requests from cache; standard/strict avoid that measured stale-risk opportunity.
Online counterfactual hit impact remains null to avoid extra Redis probes; this controlled policy workload measures the effect offline.

## Acceptance and verification

| Criterion | Result |
| --- | --- |
| 1. Scopes, race and propagation | Functional tests pass; generation-confirmed propagation samples complete: True. |
| 2. Isolation, auth, audit, self-service limiter | Pass: tenant-local scopes, rejected attempts logged without payloads. |
| 3. Hot-path I/O and overhead | No additional metadata round trips by design and tests; final `0938cb5` paired trials are valid. The few-millisecond overhead target is not demonstrated: exact-hit +13.70 ms [-25.42, 52.82], cache-off +7.49 ms [0.80, 14.17]. |
| 4. Freshness and TTL | Pass functional checks and held-out point target; small synthetic set limits accuracy claims. |
| 5. Model cache version | Pass: affected alias changes for all tenants, unrelated aliases retain hits. |
| 6. Migrations and cleanup | Pass: upgrade/downgrade/upgrade, legacy semantic candidates, bounded stale cleanup and SKIP LOCKED. |
| 7. Regression and CI | Last complete local suite: 1133 pass / 5 manual skips (before final ordering correction); final focused checks pass, coverage 99.9827%; Ruff/format/strict mypy pass. Hosted CI PASS (Python 3.11/3.12/3.13 and Compose): https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/48799495163. Final hosted suites pass 1,135 tests per runtime; the final complete local suite was not rerun after the test-only timing correction. Earlier failures remain in the evidence directory. |
| 8. Documentation | README includes model/consistency diagram, API examples in both shells, tags, freshness/TTL, configuration, evaluation and limitations. |

## Review points

- Final-build paired timing is now measured; performance acceptance remains unproven because hit overhead is +13.70 ms with a wide interval and cache-off is +7.49 ms. Hosted CI is green; local final focused checks pass, with the last completed local full-suite result retained separately.

- Request deletion can race with a concurrent store; use a generation bump for an invalidation barrier.
- Background generation state expires on failed refresh; requests then use the provider instead of serving unboundedly stale generations.
- TTL jitter clips at hard ceilings. Model/lexicon files load at startup; deploy configuration changes to every instance.
- Original held-out predictions were not rerun; a newline-only identity mapping supports Git/Windows reproducibility.
- Diagnostic attempts are retained: paired-attempt1 had one invalid Phase 7A rate-accounting trial; propagation-attempt1 lacked explicit generation confirmation. Neither is silently substituted for final qualification.
- Phase 7A match quality remains unchanged and experimental; routing and later roadmap phases were not started.

Final paired measurements: [benchmark-final.json.gz](benchmark-final.json.gz). Original ancillary measurements: [benchmark.json.gz](benchmark.json.gz). Verification: [verification.json](verification.json).
