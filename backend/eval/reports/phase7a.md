# Phase 7A qualification

**Qualification failed. Phase 7A is not fully accepted or qualified for production semantic caching.**

The matching selection was frozen on dev before the sole held-out run. Its hard-negative target was missed; runtime retains the predeclared 0.95 conservative fallback, without re-evaluating or tuning against test. Earlier failed scheduling experiments remain archived separately. Benchmark JSON contains individual HTTP samples and stage diagnostics.

## Scheduling: Topology A, mock provider, unique prompts

Each row is one 1,000-request burst with default overall deadlines. Percentages use semantic attempts; client errors are reported separately.

| Build | C | Completed / attempts | Shed | Timeouts | Errors | Max lookup ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| before | 1 | 871 / 1000 (87.10%) | 8.80% | 4.10% | 0 | 64.99 |
| after | 1 | 1000 / 1000 (100.00%) | 0.00% | 0.00% | 0 | 127.97 |
| before | 5 | 1 / 1000 (0.10%) | 98.50% | 1.40% | 0 | 46.59 |
| after | 5 | 25 / 1000 (2.50%) | 12.50% | 85.00% | 0 | 183.24 |
| before | 20 | 0 / 1000 (0.00%) | 99.30% | 0.70% | 0 | 55.07 |
| after | 20 | 1 / 979 (0.10%) | 32.28% | 67.62% | 0 | 574.15 |

### Five alternating pairs, 200 requests per trial

Positive differences mean the current build was slower. Intervals are paired Student t intervals with four degrees of freedom. Misses compare against Phase 5.1; cache-off and exact controls compare against Phase 6.1.

| Workload | Reference / current mean ms | Mean difference ms | 95% interval ms | Reference / current client errors |
| --- | ---: | ---: | ---: | ---: |
| miss-c5 | 11.15 / 155.03 | +143.88 | [+105.11, +182.65] | 0 / 0 |
| miss-c20 | 50.90 / 208.35 | +157.45 | [+147.45, +167.45] | 0 / 0 |
| disabled-p61 | 51.92 / 48.05 | -3.88 | [-14.80, +7.05] | 0 / 0 |
| exact | 54.29 / 52.49 | -1.80 | [-18.83, +15.23] | 0 / 0 |

## Calibration

Model `sentence-transformers/all-MiniLM-L6-v2`, sentence-transformers `5.7.0`; candidate 0.8, accept 0.82; lexicon `english-v1`. Dataset, lexicon and weight hashes are in the JSON artifacts.

| Split | Configuration | Paraphrase hits / N | Recall (95% Wilson) | Hard-negative false hits / N | Rate (95% Wilson) |
| --- | --- | ---: | --- | ---: | --- |
| dev | A | 44 / 48 | 91.67% [80.45%, 96.71%] | 51 / 96 | 53.12% [43.22%, 62.79%] |
| dev | B | 44 / 48 | 91.67% [80.45%, 96.71%] | 0 / 96 | 0.00% [0.00%, 3.85%] |
| dev | C | 43 / 48 | 89.58% [77.83%, 95.47%] | 0 / 96 | 0.00% [0.00%, 3.85%] |
| test | A | 72 / 72 | 100.00% [94.93%, 100.00%] | 91 / 144 | 63.19% [55.07%, 70.63%] |
| test | B | 72 / 72 | 100.00% [94.93%, 100.00%] | 3 / 144 | 2.08% [0.71%, 5.95%] |
| test | C | 72 / 72 | 100.00% [94.93%, 100.00%] | 0 / 144 | 0.00% [0.00%, 2.60%] |

### Train-only guard contributions

Individual negative recall uses all 280 train negatives; ordered rejections count only the first rejecting check. Full ablations are in calibration-dev.json.

| Guard | Negative / positive rejections | Rejection precision | Negative recall | Ordered rejections |
| --- | ---: | ---: | ---: | ---: |
| numeric | 64 / 0 | 100.00% | 22.86% | 64 |
| entity | 48 / 0 | 100.00% | 17.14% | 40 |
| order | 28 / 0 | 100.00% | 10.00% | 20 |
| polarity | 44 / 0 | 100.00% | 15.71% | 44 |
| qualifier | 20 / 0 | 100.00% | 7.14% | 20 |
| task | 40 / 0 | 100.00% | 14.29% | 40 |
| code | 20 / 0 | 100.00% | 7.14% | 12 |
| overlap | 40 / 0 | 100.00% | 14.29% | 40 |

### Dev threshold sweep (selected rows)

The JSON report contains every 0.005 increment. All rows use 48 positives and 96 hard negatives; this table does not use held-out predictions.

| Threshold | A recall | A hard-negative false hits | B recall | B hard-negative false hits |
| ---: | ---: | ---: | ---: | ---: |
| 0.800 | 91.67% | 53/96 | 91.67% | 0/96 |
| 0.820 | 91.67% | 51/96 | 91.67% | 0/96 |
| 0.850 | 52.08% | 43/96 | 52.08% | 0/96 |
| 0.900 | 16.67% | 27/96 | 16.67% | 0/96 |
| 0.950 | 0.00% | 19/96 | 0.00% | 0/96 |
| 1.000 | 0.00% | 0/96 | 0.00% | 0/96 |
| 1.000 | 0.00% | 0/96 | 0.00% | 0/96 |

### Held-out categories

Positive categories show recall; negative categories show false-hit rate. Every cell includes the count and its 95% Wilson interval. Pair independence is optimistic because slot substitutions share templates.

| Category | A: hits / N; rate [95%] | B: hits / N; rate [95%] | C: hits / N; rate [95%] |
| --- | --- | --- | --- |
| antonyms | 7/12; 58.33% [31.95%, 80.67%] | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] |
| changed_dates_times_versions | 12/12; 100.00% [75.75%, 100.00%] | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] |
| changed_numbers | 12/12; 100.00% [75.75%, 100.00%] | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] |
| changed_units | 10/12; 83.33% [55.20%, 95.30%] | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] |
| code_change | 12/12; 100.00% [75.75%, 100.00%] | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] |
| different_task | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] |
| entity_swap | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] |
| language_api | 4/12; 33.33% [13.81%, 60.94%] | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] |
| negation | 4/12; 33.33% [13.81%, 60.94%] | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] |
| paraphrase_business | 18/18; 100.00% [82.41%, 100.00%] | 18/18; 100.00% [82.41%, 100.00%] | 18/18; 100.00% [82.41%, 100.00%] |
| paraphrase_coding | 18/18; 100.00% [82.41%, 100.00%] | 18/18; 100.00% [82.41%, 100.00%] | 18/18; 100.00% [82.41%, 100.00%] |
| paraphrase_knowledge | 18/18; 100.00% [82.41%, 100.00%] | 18/18; 100.00% [82.41%, 100.00%] | 18/18; 100.00% [82.41%, 100.00%] |
| paraphrase_support | 18/18; 100.00% [82.41%, 100.00%] | 18/18; 100.00% [82.41%, 100.00%] | 18/18; 100.00% [82.41%, 100.00%] |
| qualifier | 7/12; 58.33% [31.95%, 80.67%] | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] |
| question_type | 11/12; 91.67% [64.61%, 98.51%] | 3/12; 25.00% [8.89%, 53.23%] | 0/12; 0.00% [0.00%, 24.25%] |
| role_order | 12/12; 100.00% [75.75%, 100.00%] | 0/12; 0.00% [0.00%, 24.25%] | 0/12; 0.00% [0.00%, 24.25%] |
| unrelated | 0/24; 0.00% [0.00%, 13.80%] | 0/24; 0.00% [0.00%, 13.80%] | 0/24; 0.00% [0.00%, 13.80%] |

## Guard and verifier cost

Guard train-pair p50/p95: 49.19 / 78.41 microseconds. These measure the ordered pipeline including short circuits.

The original 40-pair smoke set has 0/20 guarded near-miss hits and 1/20 paraphrase hits at its original 0.95 threshold, using the archived real-model similarities. This is an offline guard replay, not a new HTTP or model measurement.

| Verifier | Dev p50 / p95 ms | Dev recall after guards |
| --- | ---: | ---: |
| cross-encoder/ms-marco-TinyBERT-L2-v2 | 4.84 / 10.77 | 52.08% |
| cross-encoder/ms-marco-MiniLM-L2-v2 | 7.33 / 12.11 | 89.58% |

Neither verifier reduced dev false hits beyond the guards; both lost recall. Verification remains disabled, with no verifier weights shipped in the API image.

## Mixed traffic

Each run uses 80 requests: 40 exact repeats, 20 held-out paraphrases and 20 unique prompts. Seeding occurs at zero delay; timed requests use no-store so hits cannot change the workload. Each seed has its own context, preventing accidental cross-seed matches. False-hit counts test source-entry attribution with synthetic labels and a mock echo provider; they do not measure real answer correctness. Shadow serves no entries, so its served false-hit count is zero by construction; this does not validate every hypothetical shadow match. Costs use mock rates and exclude local embedding CPU.

| Delay ms | C | Mode | Mean / p50 / p95 ms | Exact / semantic hits | False hits / client errors | USD saved | Shadow outcomes / projected USD |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | --- |
| 500 | 5 | off | 508.73 / 507.66 / 518.71 | 0 / 0 | 0 / 0 | 0 | {} / 0 |
| 500 | 5 | exact | 259.53 / 270.63 / 525.08 | 40 / 0 | 0 / 0 | 0.00100000 | {} / 0 |
| 500 | 5 | semantic | 197.57 / 23.33 / 576.17 | 40 / 13 | 0 / 0 | 0.00128900 | {} / 0 |
| 500 | 5 | semantic_shadow | 542.28 / 533.48 / 606.99 | 0 / 0 | 0 / 0 | 0 | {'no_candidate': 20, 'would_hit': 53, 'would_reject:below_accept_threshold': 6, 'would_reject:embedder_busy': 1} / 0.00128900 |
| 500 | 20 | off | 530.77 / 528.41 / 556.05 | 0 / 0 | 0 / 0 | 0 | {} / 0 |
| 500 | 20 | exact | 280.18 / 291.97 / 573.85 | 40 / 0 | 0 / 0 | 0.00100000 | {} / 0 |
| 500 | 20 | semantic | 359.37 / 362.49 / 684.18 | 40 / 0 | 0 / 0 | 0.00100000 | {} / 0 |
| 500 | 20 | semantic_shadow | 597.32 / 597.39 / 671.46 | 0 / 0 | 0 / 0 | 0 | {'no_candidate': 17, 'would_hit': 51, 'would_reject:below_accept_threshold': 4, 'would_reject:lookup_timeout': 8} / 0.00124500 |
| 1500 | 5 | off | 1521.92 / 1519.52 / 1551.27 | 0 / 0 | 0 / 0 | 0 | {} / 0 |
| 1500 | 5 | exact | 759.97 / 764.07 / 1515.44 | 40 / 0 | 0 / 0 | 0.00100000 | {} / 0 |
| 1500 | 5 | semantic | 542.84 / 26.82 / 1579.74 | 40 / 13 | 0 / 0 | 0.00128900 | {} / 0 |
| 1500 | 5 | semantic_shadow | 1532.42 / 1530.62 / 1558.86 | 0 / 0 | 0 / 0 | 0 | {'no_candidate': 20, 'would_hit': 53, 'would_reject:below_accept_threshold': 7} / 0.00128900 |
| 1500 | 20 | off | 1527.93 / 1519.37 / 1561.19 | 0 / 0 | 0 / 0 | 0 | {} / 0 |
| 1500 | 20 | exact | 824.30 / 898.39 / 1769.43 | 40 / 0 | 0 / 0 | 0.00100000 | {} / 0 |
| 1500 | 20 | semantic | 852.25 / 865.00 / 1675.33 | 40 / 0 | 0 / 0 | 0.00100000 | {} / 0 |
| 1500 | 20 | semantic_shadow | 1590.19 / 1573.99 / 1720.34 | 0 / 0 | 0 / 0 | 0 | {'no_candidate': 12, 'would_hit': 40, 'would_reject:below_accept_threshold': 6, 'would_reject:lookup_timeout': 22} / 0.00097000 |

## Acceptance signals

```json
{
  "phase7a_accepted": false,
  "completion_target_c1_c5": false,
  "mean_overhead_target": false,
  "hard_negative_observed_rate_target": false,
  "probe_client_errors": 0,
  "paired_client_errors": 0,
  "mixed_client_errors": 0,
  "mixed_runs": 16,
  "mixed_served_false_hits": 0,
  "probe_lookup_margin_met": false,
  "hosted_ci": "not verified; see verification record",
  "runtime_accept_threshold": 0.95,
  "frozen_dev_accept_threshold": 0.82,
  "smoke_near_miss_false_hits": 0
}
```

| Criterion | Result |
| --- | --- |
| 1. Starvation, completion, overhead and deadline targets | Missed; see scheduling measurements and scheduling-findings.md |
| 2. Smoke safety and held-out hard-negative rate | Smoke 0/20 false hits; frozen selection's hard-negative rate 2.08% (target 1.00%) |
| 3. Held-out recall for A/B/C with counts and intervals | Reported above |
| 4. Guard reasons, shadow outcomes and fail-safe verification | Covered by the local HTTP, guard and verifier tests |
| 5. Calibration metadata, mismatch warnings and forced overrides | Artifacts committed; conservative runtime fallback retained; admin tests pass |
| 6. Shadow mode never serves | Covered by HTTP tests and mixed raw samples |
| 7. Regression checks and hosted CI | Local checks recorded in verification.json; hosted check blocked by GitHub connectivity and missing CLI authentication |
| 8. README and scope boundaries | Updated; Phase 7B features remain deferred |

## Local validation

Default Linux suite: 846 passed, 5 real-model tests deselected. Application statement coverage: 99.9808%; all application files meet the 90% module gate. Ruff, formatting and strict mypy pass. Separate cached-weight checks: 4 passed and 1 optional ONNX check skipped. These reproduce dev calibration and verifier scores, not held-out finalization.

The first Linux suite failed because an audit assertion counted an unrelated background maintenance warning. The assertion now checks the single expected audit event and its tenant/threshold; the complete rerun passed. Both logs are preserved. Hosted CI remains unverified: the earlier push could not connect to github.com:443 and gh reported no login.

Raw measurements: `step0-final/` (probes and paired samples), `mixed.json`, `calibration-dev.json`, `test-final.json`; large HTTP files use `.json.gz`. See `scheduling-findings.md` for the six root-cause hypotheses and limits.

The interrupted 14-run mixed matrix is preserved as `mixed-partial-14.json.gz`; the mixed table uses the subsequent complete matrix. Earlier failed and incomplete scheduling directories remain diagnostic evidence only.

See `verification.json` for final local checks and hosted CI status. The calibrated policy is English-oriented and heuristic. Synthetic coverage, small category sample sizes, romanized non-English text, identifier ambiguity and limited negation scope leave residual false-hit risk. There is no guarantee of answer correctness; use shadow mode before enabling semantic reuse.
