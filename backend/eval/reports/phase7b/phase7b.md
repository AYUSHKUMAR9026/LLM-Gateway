# Phase 7B cache lifecycle qualification ? partial

**Final-build qualification is incomplete.** The complete measurements below precede the final correction moving generation capture before admission. Final focused checks pass. Hosted CI passes all three Python runtimes and Compose at `7728932`: https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/48799495163. Final-build paired timing remains unqualified.

Application benchmark revision: `6b3a0d460d055b4da447cc70a3af2738f026007d`; Phase 7A baseline: `040360b`.
Session: 2026-12-11T13:08:47.031107+00:00 to 2026-12-11T13:23:13.730907+00:00 (Topology A).

Exact mode, mock provider, default timeouts; 200 requests at C20 per trial, five alternating pairs.
Latency percentiles pool the 1,000 requests per build/case; throughput divides requests by measured elapsed time.
Intervals use the five paired mean differences (Student t, df=4); positive differences are slower.

| Workload / build | Mean ms | p50 ms | p95 ms | req/s | Request Redis commands | Cache GET | Async writes |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| exact-miss / baseline | 32.34 | 30.10 | 56.09 | 584.1 | 3.000 | 1.0 | 1.0 |
| exact-miss / current | 34.02 | 32.63 | 50.37 | 559.3 | 3.000 | 1.0 | 1.0 |
| exact-hit / baseline | 38.04 | 33.83 | 69.92 | 491.7 | 3.000 | 1.0 | 0.0 |
| exact-hit / current | 40.58 | 35.41 | 86.74 | 461.9 | 3.000 | 1.0 | 0.0 |
| cache-off / baseline | 33.58 | 30.47 | 69.80 | 554.3 | 2.000 | 0.0 | 0.0 |
| cache-off / current | 33.25 | 28.95 | 63.72 | 557.9 | 2.000 | 0.0 | 0.0 |

Request Redis commands include admission and after-response accounting. Async cache writes are separate.
No generation or freshness decision performs request-path Redis/Postgres I/O.

| Paired workload | Mean difference ms | 95% interval ms |
| --- | ---: | --- |
| exact-miss | +1.68 | [-1.25, 4.61] |
| exact-hit | +2.54 | [-12.70, 17.79] |
| cache-off | -0.33 | [-7.13, 6.48] |

Classifier: p50 12.67 µs, p95 30.05 µs (2100 short train/dev prompts).
All measured latency trials valid: **True**. Client errors: 0.

## Invalidation propagation

Time starts after invalidation response receipt and includes a miss probe plus process-generation confirmation.
Same-instance logical invalidation occurs before the call returns; the table includes HTTP observation cost.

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
| 3. Hot-path I/O and overhead | No additional metadata round trips by design and tests; recorded pre-final paired trials are valid, but final-build timing is not requalified. See intervals above; noisy intervals limit any claim of a tight upper bound on mean overhead. |
| 4. Freshness and TTL | Pass functional checks and held-out point target; small synthetic set limits accuracy claims. |
| 5. Model cache version | Pass: affected alias changes for all tenants, unrelated aliases retain hits. |
| 6. Migrations and cleanup | Pass: upgrade/downgrade/upgrade, legacy semantic candidates, bounded stale cleanup and SKIP LOCKED. |
| 7. Regression and CI | Last complete local suite: 1133 pass / 5 manual skips (before final ordering correction); final focused checks pass, coverage 99.9827%; Ruff/format/strict mypy pass. Hosted CI PASS (Python 3.11/3.12/3.13 and Compose): https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/48799495163. Final hosted suites pass 1,135 tests per runtime; the final complete local suite was not rerun after the test-only timing correction. Earlier failures remain in the evidence directory. |
| 8. Documentation | README includes model/consistency diagram, API examples in both shells, tags, freshness/TTL, configuration, evaluation and limitations. |

## Review points

- Final acceptance is partial: final-build paired timing remains outstanding. Hosted CI is green; local final focused checks pass, with the last completed local full-suite result retained separately. No final-build benchmark numbers are fabricated.

- Request deletion can race with a concurrent store; use a generation bump for an invalidation barrier.
- Background generation state expires on failed refresh; requests then use the provider instead of serving unboundedly stale generations.
- TTL jitter clips at hard ceilings. Model/lexicon files load at startup; deploy configuration changes to every instance.
- Original held-out predictions were not rerun; a newline-only identity mapping supports Git/Windows reproducibility.
- Diagnostic attempts are retained: paired-attempt1 had one invalid Phase 7A rate-accounting trial; propagation-attempt1 lacked explicit generation confirmation. Neither is silently substituted for final qualification.
- Phase 7A match quality remains unchanged and experimental; routing and later roadmap phases were not started.

Raw measurements: [benchmark.json](benchmark.json). Verification: [verification.json](verification.json).
