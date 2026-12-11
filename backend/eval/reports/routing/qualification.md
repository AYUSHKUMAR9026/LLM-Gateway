# Phase 8 routing qualification

Final gateway benchmark snapshot: `c33a2fa24d4afe37686b726d9e27d93bfc00fca9`.
Phase 7B baseline: `2f0d380`. This includes the accounting shutdown and missing-rule-data
fail-safe fixes. Earlier measurements remain historical; tables below use the final run.

Real-provider smoke collection: **not run**. No provider key was inspected or
used; the optional smoke was skipped because no verified free-tier mapping was
selected. Full real collection, real-output training, real dev selection and
real held-out evaluation are **PENDING the developer's run**. No claim of real
quality retention or savings is made. All training qualification uses explicitly
synthetic fixture responses. Runtime ML defaults to rules unless selected; the
committed artifact is a conservative untrained three-tier bootstrap.

## Paired mock HTTP measurements

Session: 2026-12-11 20:17:55–20:23:37 UTC. Topology A: generator and one API
subprocess in one Linux container on native storage, separate Compose Postgres
and Redis services, mock provider, cache off, default gateway timeouts. There
were no simultaneous test workloads. Each case uses five alternating pairs,
200 requests at C20 per trial. All 20 trials are valid; all 4,000 measured
requests returned 200 with complete Redis attribution. Warmups are excluded.

`auto` is compared with Phase 7B explicit requests to the **same mock alias**,
since Phase 7B does not implement auto. All live route headers selected `bench`.
Percentiles pool 1,000 observations per build/case. Throughput is total requests
divided by summed measured trial duration. Intervals use five paired mean
differences, Student t, df=4; positive values mean slower requests.

| Case | Build | Mean ms | p50 ms | p95 ms | Requests/s | Redis calls/request |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Explicit, routing off | Phase 7B | 30.16 | 25.16 | 69.90 | 621.3 | 2.000 |
| Explicit, routing off | Phase 8 | 35.00 | 27.51 | 84.38 | 534.4 | 2.000 |
| Same-model reference for auto | Phase 7B | 35.52 | 29.55 | 78.56 | 529.9 | 2.000 |
| Auto, routing on | Phase 8 | 33.86 | 29.56 | 71.03 | 554.4 | 2.000 |

| Paired difference | Mean ms | 95% interval ms |
| --- | ---: | --- |
| Explicit/off | +4.84 | [-6.48, 16.17] |
| Auto/on | -1.66 | [-11.65, 8.34] |

Mean differences are within approximately five milliseconds in this session.
The first explicit pair differed by +20.21 ms and is retained. The wide intervals
do not establish a few-millisecond bound or a statistically significant change.
Redis commands remain exactly two per request in every trial.

Raw observations: [benchmark.json.gz](benchmark.json.gz), a compressed copy of
the complete raw JSON (requests, diagnostics, all 20,000 CPU timing samples and
category/difficulty distribution). Local uncompressed path:
`backend/eval/reports/routing/raw/benchmark-qualified.json`. Summary:
[benchmark-summary.json](benchmark-summary.json).

## CPU decision measurements

10,000 varied generated-corpus prompts per engine in the same session. Timings
wrap the complete decision call. ML uses the untrained conservative artifact,
including shared hashed-feature extraction and sparse inference; learned
nonzero weights can change timings and must be remeasured after installation.

| Engine | Mean µs | p50 µs | p95 µs | p99 µs |
| --- | ---: | ---: | ---: | ---: |
| Rules | 38.16 | 26.56 | 47.93 | 124.51 |
| ML | 126.02 | 106.58 | 198.82 | 493.14 |

Both meet the approximate 1 ms / 2 ms p95 targets on this host. Unit tests use
3 ms / 6 ms margins to tolerate shared-runner scheduling noise. No routing
network, embedding or provider call occurs.

## Rule distribution sanity

Balanced policy, 640 generated prompts, three eligible mock tiers. These counts
describe heuristics, not verifier pass rates or validated quality.

| Category | Small | Medium | Powerful |
| --- | ---: | ---: | ---: |
| Arithmetic | 72 | 8 | 0 |
| Classification | 67 | 13 | 0 |
| Extraction | 0 | 80 | 0 |
| Transformation | 22 | 58 | 0 |
| Constraints | 72 | 8 | 0 |
| Logic | 0 | 58 | 22 |
| Snippet output | 0 | 80 | 0 |
| Multiple choice | 0 | 80 | 0 |

| Difficulty | Small | Medium | Powerful |
| --- | ---: | ---: | ---: |
| 1 | 62 | 98 | 0 |
| 2 | 58 | 102 | 0 |
| 3 | 55 | 103 | 2 |
| 4 | 30 | 40 | 10 |
| 5 | 28 | 42 | 10 |

Within the harder logic family, additional order constraints promote more
requests to powerful. Many other families stay in one tier: the rules are
lexical and cannot establish actual model difficulty. The default corpus has
twice as many difficulty 1–3 examples as difficulty 4–5 examples; compare tier
fractions, not absolute counts across difficulty levels.

## Validation and decisions to review

The full local Python 3.12 suite passed 1,785 tests (7 skipped). The full local
Python 3.11 suite passed 1,787 tests (7 skipped) after the shutdown fix. Latest
focused routing checks pass 653 tests, including missing-rule-data fallback. Combined
runtime, focused and offline fitting coverage is 99.9853%, above the 99.9808%
baseline, with 100% coverage on every new routing/evaluation module.

Hosted CI passes all jobs on `9d44244`: Python 3.11/3.12/3.13 each pass
**1,788 tests** (7 skipped), and the offline sklearn job passes two tests.
The combined hosted artifacts, analyzed under Python 3.12, cover **99.985279%**
of 6,793 statements; only the pre-existing `app/eval/finalize.py:125` remains
uncovered. Every new routing/evaluation module has 100% coverage. See
[verification.json](verification.json) and
[the green hosted run](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/48868353281).

The first hosted runs passed Python 3.12/3.13, Compose and offline checks but
Python 3.11 hung during shutdown. The local reproduction showed a maintenance
worker continuing after cancellation. Limit-service shutdown now reissues
cancellation without awaiting a potentially consumed first request indefinitely.
This changes shutdown only, and its regression test deliberately consumes the
first cancellation before checking completion. The next hosted attempt failed
before tests because Docker Hub's OAuth token endpoint returned HTTP 500 while
pulling the pinned Postgres image. CI now retries service startup up to three
times and allows every matrix job to finish. All three Python matrix jobs,
Compose and offline checks subsequently passed. The final coverage aggregation
job uses explicit artifact files; final run details are in verification.json.

The real CLI fixture run generated 640 prompts, fitted on train, evaluated all
eight leave-one-category-out dev holdouts and consumed the fixture test split
once (128 dev and 192 test prompts). Committed fixture reports explicitly label
their manufactured responses and arbitrary cost units. They establish tooling
arithmetic and execution, not real quality or savings.

The routing decision carries the requested alias, chosen tier/model, policy,
engine/version, score or confidence, reason codes, ordered fallback tiers,
override source and measured microseconds. Phase 9 alone will execute escalation.
Policy hints that fail validation or capability/allow-list checks are ignored
and flagged. Invalid admin input follows the existing HTTP 400 convention.

Auto cache identity deliberately excludes the selected model and routing hints;
route headers describe the current decision, which can differ from the cached
answer's origin. A policy-version bump invalidates auto entries. The cache
namespace also supports existing request/model invalidation APIs. Admission
still uses current routed candidate-chain prices before lookup.

The inference deadline is a soft elapsed 20 ms check after bounded CPU extraction,
not preemption of arbitrary Python work. Hard capabilities are checked before
scoring. Configured tiers are derived from tenant-allowed routing models; a
missing high tier maps to the configured ceiling before capability promotion.
Capability failure never downgrades below that mapped choice.

Dataset splits group phrasing families. The corpus and verifier tasks are
synthetic and English-only; related templates remain correlated. Constraint and
regex checks are weak. JSON Schema validation verifies structure only and rejects
references so it performs no network access. Free-tier costs are notional.
Cross-tier execution fallbacks are recorded but excluded from labels/metrics;
use dedicated collection aliases without such fallbacks. A single collector and
shared durable UTC daily ledger are required per provider account.

Scikit-learn, scipy and numpy exist only in the optional `eval` dependency group.
The default hosted runtime matrix stays lightweight; a separate offline job
tests fitting and parity, and a combined coverage job retains the previous
99.9808% coverage gate. This split is needed to measure offline fitting without
installing scientific dependencies into runtime CI.

Deferred: quality checks, cascading, general evaluation, real-traffic training,
embedding routing, online learning, observability stack and dashboard.
