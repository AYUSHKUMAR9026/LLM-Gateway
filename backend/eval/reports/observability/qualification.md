# Phase 10 qualification

Runtime revision: `206dd74`; Phase 9 baseline: `18881e9`.
Topology A: one Linux container holds generator and API subprocess; separate Compose
PostgreSQL and Redis services. Native container source storage, zero-latency mocks,
default timeouts, 200 requests at concurrency 20. Five alternating triples per case
(Phase 9, off, on; reversed on alternate pairs). No test load during measurements.
This is a shared Windows/WSL2 Docker host, without CPU pinning. Intervals describe
this session and are not worst-case bounds. Diagnostic timers and operation counting
are enabled only in separate trials. All benchmarks use route exposition; Compose
and endpoint tests additionally verify the default separate-port mode.

Primary valid trials: **60/60**.

After measurement, route access without a configured token was made fail-closed,
the separate listener gained restart-safe socket reuse, and stage histograms were
limited to chat requests. Diagnostic stage samples already excluded control requests.

## Redis carry-over

Historical Phase 9 failures were unclassified and their individual exception types
cannot be recovered. A 33,411 us EVALSHA stall was observed before Redis recreation;
it exceeded the unchanged 25 ms deadline, but no retained snapshot proves fsync
causality. Native named-volume placement and before/after persistence, SLOWLOG and
latency-history captures are retained. The proven application defects were a top-up
deadline that included event-loop scheduling and infrastructure errors being treated
as limit refusals. Top-ups now use the existing I/O worker deadline and fail mode.
Fail-open permits an unreserved escalation, logs `escalated_unreserved`, counts skipped
accounting and settles actual usage for reconciliation. Fail-closed and genuine limit
refusals block. Default timeouts are unchanged. New exceptions have bounded timeout,
connection, script and other classifications. See the observability runbook for AOF
durability trade-offs and evidence limitations.

| Rerun | Escalations | Top-ups | Redis errors | Valid |
| --- | --- | --- | --- | --- |
| 10% on / same-session off control | 20/200 | 20 | 0 | True |

## Request measurements

Latency percentiles pool the 1,000 requests per variant. Throughput is the mean of
five trial throughputs. Paired differences use five trial means, Student t, df=4.

| Case | Variant | Mean ms | p50 ms | p95 ms | req/s |
| --- | --- | --- | --- | --- | --- |
| explicit | phase9 | 38.03 | 32.55 | 76.66 | 503.6 |
| explicit | off | 41.64 | 36.37 | 88.50 | 456.9 |
| explicit | on | 39.05 | 35.64 | 68.29 | 477.1 |
| auto | phase9 | 45.94 | 39.88 | 96.15 | 411.6 |
| auto | off | 42.39 | 38.40 | 79.24 | 443.1 |
| auto | on | 36.71 | 32.77 | 65.65 | 516.0 |
| cache_hit | phase9 | 54.86 | 43.69 | 121.35 | 377.3 |
| cache_hit | off | 52.86 | 47.16 | 95.84 | 365.2 |
| cache_hit | on | 53.42 | 48.66 | 94.88 | 365.1 |
| cascade_accept | phase9 | 49.56 | 44.93 | 91.34 | 382.5 |
| cascade_accept | off | 52.11 | 47.66 | 91.93 | 362.8 |
| cascade_accept | on | 54.35 | 48.11 | 107.91 | 357.8 |

| Case | Comparison | Delta ms | 95% interval ms |
| --- | --- | --- | --- |
| explicit | phase9_vs_off | +3.61 | [-6.97, +14.18] |
| explicit | phase9_vs_on | +1.02 | [-8.26, +10.30] |
| explicit | off_vs_on | -2.58 | [-8.32, +3.15] |
| auto | phase9_vs_off | -3.55 | [-11.26, +4.16] |
| auto | phase9_vs_on | -9.23 | [-19.07, +0.61] |
| auto | off_vs_on | -5.68 | [-8.33, -3.02] |
| cache_hit | phase9_vs_off | -2.00 | [-30.90, +26.91] |
| cache_hit | phase9_vs_on | -1.44 | [-21.38, +18.49] |
| cache_hit | off_vs_on | +0.55 | [-17.96, +19.06] |
| cascade_accept | phase9_vs_off | +2.55 | [-10.41, +15.50] |
| cascade_accept | phase9_vs_on | +4.79 | [-11.31, +20.89] |
| cascade_accept | off_vs_on | +2.24 | [-19.14, +23.62] |

The target of a few milliseconds must be judged against these intervals;
a small point estimate with a wide interval does not establish an upper bound.
The initial 25 ms absolute overhead SLO is an operating target, not a claim
that these high-concurrency mock measurements meet it.

## Where time goes

Each cell is **p50 / p95 ms**, from 200 diagnostic requests.
Stage percentiles do not add to request percentiles; settlement can finish after
client delivery. Marks attribute intervening work until the next stage.

| Stage | explicit | auto | cache_hit | cascade_accept |
| --- | --- | --- | --- | --- |
| auth | 0.631 / 3.574 | 0.822 / 5.818 | 0.536 / 3.558 | 0.618 / 4.467 |
| route | 0.894 / 3.560 | 1.296 / 5.525 | 1.062 / 4.375 | 1.632 / 4.194 |
| admission | 12.355 / 27.580 | 19.995 / 36.460 | 13.523 / 21.447 | 15.400 / 25.534 |
| cache_lookup | 0.015 / 0.044 | 0.017 / 0.047 | 15.078 / 23.856 | 0.015 / 0.041 |
| execute | 5.512 / 19.565 | 8.517 / 29.768 | 0.000 / 0.000 | 3.218 / 6.897 |
| evaluate | 0.000 / 0.000 | 0.000 / 0.000 | 0.000 / 0.000 | 8.203 / 16.230 |
| settle | 11.241 / 33.595 | 16.500 / 39.865 | 14.009 / 27.207 | 11.387 / 21.705 |
| log_enqueue | 0.059 / 0.131 | 0.078 / 0.194 | 0.048 / 0.135 | 0.056 / 0.189 |
| gateway overhead | 32.453 / 59.100 | 50.750 / 79.410 | 45.161 / 65.313 | 42.801 / 61.314 |

Gateway overhead is ASGI/accounting wall time minus the sum of measured upstream
attempt durations (including retries, fallback and cascade), clamped at zero.

| Case | Metric operations / request |
| --- | --- |
| explicit | 29.52 |
| auto | 31.54 |
| cache_hit | 30.53 |
| cascade_accept | 31.55 |

Operation counts include background and diagnostic control-request operations
during the measurement window; they are an approximate per-request allocation.

| Bound operation | Mean us |
| --- | --- |
| counter | 0.345 |
| histogram | 0.748 |
| gauge | 0.349 |
| noop | 0.033 |

Each microbenchmark uses five samples of 100,000 operations. Histogram and gauge
measurements include the small fixed argument wrapper, but no binding lookup.

## Scraping

Synthetic tenant scaling uses 30 ASGI scrapes per case under continuous counter updates.
It measures threaded exposition and standard process collector work, without DB tenants.
Disabled means tenant labels off; capped means top 50; uncapped means max 500, still
subject to the global budget. Bound series include untouched pre-bound children; emitted
series count the actual payload. No high-cardinality identity enters another label.

| Tenants | Mode | Bound | Emitted | Bytes | p50 ms | p95 ms |
| --- | --- | --- | --- | --- | --- | --- |
| 10 | disabled | 2673 | 129 | 14649 | 1.29 | 2.59 |
| 10 | capped | 2772 | 147 | 15787 | 1.31 | 2.18 |
| 10 | uncapped | 2772 | 147 | 15790 | 1.24 | 1.71 |
| 50 | disabled | 2673 | 129 | 14665 | 1.20 | 1.59 |
| 50 | capped | 3132 | 227 | 20825 | 1.87 | 3.98 |
| 50 | uncapped | 3132 | 227 | 20820 | 1.83 | 2.57 |
| 500 | disabled | 2673 | 129 | 14665 | 1.37 | 2.92 |
| 500 | capped | 3132 | 229 | 20942 | 1.99 | 2.45 |
| 500 | uncapped | 7182 | 1127 | 78227 | 7.47 | 15.46 |

Five alternating scrape/control pairs at the configured 15-second interval.
These short traffic trials usually contain one scrape each; intervals, not point
estimates alone, determine what request-latency effects this session can resolve.

| Case | Scrapes | Scrape p50/p95 ms | Request delta ms | 95% interval ms |
| --- | --- | --- | --- | --- |
| explicit | 5 | 29.77 / 43.14 | -4.11 | [-9.38, +1.17] |
| auto | 5 | 35.85 / 59.56 | +2.20 | [-11.96, +16.37] |
| cache_hit | 5 | 41.68 / 50.59 | +2.24 | [-10.18, +14.66] |
| cascade_accept | 5 | 36.69 / 49.77 | -3.63 | [-25.29, +18.03] |

Earlier 20 Hz stress results are retained separately. Optional Redis/PostgreSQL
exporter service overhead is not qualified; those services are disabled in these trials.
Their optional profile is provided, and standard process collector cost is included.

## Acceptance and limitations

See [verification.json](verification.json) for local and hosted receipts.
All new observability modules achieved 100% coverage in the local full run and latest
focused run, including the exposure fixes. Hosted CI gates
every new module at 90% plus the unchanged combined baseline of 99.9808%.
The metrics catalog, cardinality cap, no-op/safety, stage/GC/loop probes, tokens,
separate listener, multiprocess exposition, real mock errors/cascade/judge and top-up
fail modes are tested. All 21 alerts have positive and idle promtool fixtures; all
six dashboards load and their panel queries parse in the Compose smoke check.

Review: historical infrastructure cause remains unproven; tenant selection is fixed
at startup; tenant-controlled timing headers are deferred; multiprocess gauges sum
worker-local state and separate-port mode requires one worker. No streaming-provider
TTFT performance guarantee is inferred from non-streaming mock trials. Optional exporter
overhead is unmeasured. Metrics overhead acceptance depends on the intervals above.

Dashboard application (11), k6/hardening (12), tracing, aggregation and alert delivery
are deferred. No prompt, answer or credential content is recorded in these artifacts.

## Raw artifacts

- [Final pairs and stages](benchmark-final.json)
- [Final scrape scaling and microbenchmark](scrape-micro-final.json)
- [Step 0 paired rerun](step0-escalation-final.json)
- [Before evidence](redis-before-qualified.json) and [after evidence](redis-after-qualified.json)
- Earlier `benchmark*.json`, `stages.json` and `scrape-micro*.json` are retained
  diagnostics, not silently substituted final evidence. The initial harness rendered
  unused series before traffic; an early cache validator checked the wrong header spelling;
  a later full cache case was repeated after two baseline Redis errors. All originals remain.

Hosted status: success
