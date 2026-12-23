# Phase 12B provisional qualification

The baseline is `bd9ba23033d9ff5f9f6ea6444c7ba0b3187779de` on GitHub `main`. The reviewed
Phase 12A.2 revision and checkpoint could not be identified. All experiments use isolated synthetic
tenants. The baseline CI and Dashboard workflows passed on `main`. All performance findings remain
provisional. [Hardening qualification](../hardening/qualification.md),
[Baseline CI](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/50623085479),
[Baseline Dashboard](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/50623085502)

The host is Windows 11 on an Intel Core Ultra 5 125H with 18 logical cores. Docker Desktop 29.5.3
reported 18 CPUs and 7.47 GiB of VM memory. The host preflight captured 1.47 GiB available,
13% sampled background CPU, and a OneDrive checkout. These conditions constrain transferability.
[Host preflight](environment.json)

## Phase 12B.2 closeout

Remote `main` and `phase12a-system-hardening` both point to the baseline above.
No reviewed Phase 12A.2 branch, tag, or pull request was found. GitHub Actions
reported success for [CI](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/50748924677),
[Dashboard](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/50748924616), and
[Performance smoke](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/50748925047)
at `396c42508f4eb89a0f52c54ff1a4f7edd7a4c58b`.

The first no-repeat cold-cache baseline had 373 `budget_unavailable` and 497
`redis_unavailable` responses, with zero policy rejects. The former reports a
busy rebuild after 100 unsuccessful acquire attempts. The 373 responses therefore
account for 37,300 of the 45,059 recorded acquire commands. The latter error code
includes transport and accounting availability failures.
The historical cascade evidence has 1,793 Redis-unavailable and 545
budget-unavailable responses across all its arms, as well as two trials with
failed preflight. These responses cannot be attributed to the evaluator.

A deterministic cancellation during the budget rebuild's PostgreSQL read
found that the owned Redis lease would persist until its 30-second expiry.
`0e16428` releases that lease on an unsuccessful rebuild, checking the owner
atomically so a worker cannot release its successor's lease. Redis unavailability
can still prevent cleanup, in which case the lease expiration remains the
backstop. Fail-closed enforcement and configured timeouts are unchanged. The
regression does not attribute every historical 503 to this path. The historical
logs do not correlate individual Redis failures with command latency, event-loop
delay or persistence stalls.

A stable-clock comparative warm-up still returned both availability error
codes. A separate deterministic regression reproduced an acquire command
that installed a rebuild lease but lost the reply. The recovery now attempts
the same owner-checked release after an unknown acquire outcome, preserving
the original exception or fail-open result. If Redis remains unavailable,
lease expiry still bounds the hold. The comparative series was already
running on the preceding image. Its recorded revision is preserved.

Cold-cache request records distinguish misses from admission failures. Among the
4,500 repeat-labelled requests in the five 90% candidate arms, 3,310 hit,
275 completed as misses, and 915 were skipped with 503. At 75%, the corresponding
counts were 2,138 hits, 854 successful misses, and 758 skipped with 503 out of
3,750 repeats. Admission failures explain part of the hit-rate gap. The records
do not observe exactly when the preceding cache write became visible, so they
cannot partition the remaining misses into concurrent fills and other causes.

Two 30-second topology B diagnostics used the same code revision
`afa561ec2de8053f2d24d96453c3048dc636f06e`, 50 ms deterministic mock and 20
offered rps. The reused fixture had 1,864 budgeted synthetic tenants by the
end of its run. The fresh fixture started empty and created four synthetic
tenants for the run. Budget maintenance scans budgeted tenants in both fixtures.

| Fixture | Success | Achieved rps | p95 ms | p99 ms | Max checked-out PostgreSQL connections |
| --- | ---: | ---: | ---: | ---: | ---: |
| Reused | 601 / 601 | 19.992 | 128 | 179 | 3 |
| Fresh | 601 / 601 | 19.993 | 104 | 180 | 0 |

Both diagnostics recorded zero dropped iterations, usage drops and active
reservations after flush. Both collected seven complete samples with a maximum
sample gap under 5.01 seconds and clock drift below 5 ms. The two windows were
sequential and only intended to verify fixture and sampler behavior. Preserve
`raw/closeout-arrival-20.json` and `raw/closeout-fresh-arrival-20.json` with their
resource journals and compressed events.

The follow-on sweep reused the new Compose project. It started the four
successive arms with 4, 8, 12 and 16 budgeted fixture tenants. Each arm used
the same 50 ms upstream, 25 ms admission timeout, and 30-second open-loop load.

| Offered rps | Achieved rps | Successful / issued | p95 ms | p99 ms | Dropped iterations |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 40 | 39.95 | 1,201 / 1,201 | 116 | 176 | 0 |
| 60 | 59.82 | 1,800 / 1,800 | 137 | 189 | 0 |
| 70 | 69.80 | 2,099 / 2,101 | 131 | 209 | 0 |
| 80 | 79.82 | 2,400 / 2,400 | 647 | 979 | 0 |

The 80 rps arm failed the 250 ms p95 target and ended the sweep. Between
70 and 80 rps, maximum active k6 VUs rose from 14 to 80 and the shared Python
process went from 68% to 79% of one core in sampled intervals. No PostgreSQL
checkout was observed in the measurement samples. These signals narrow the
bottleneck to queueing outside the sampled PostgreSQL pool but do not distinguish
the shared Python event loop from generator or transport scheduling.

The 70 rps arm observed three client-side Redis timeouts, two unexpected HTTP
responses, and one reconciliation retry. All reservations cleared by the
post-flush sample in every arm. The live Redis snapshot showed sub-millisecond
p99 EVALSHA server execution, no connection rejections, no evictions, and no
delayed AOF fsyncs since startup. The snapshot does not exclude individual
outliers or establish what delayed each client timeout.
`raw/closeout-redis-live.txt` and `raw/load/closeout-arrival-*.json` retain the
diagnostics.

The ten-minute repeat at 70 offered rps achieved 70.00 rps over 600.40
monotonic seconds. It returned 41,999 successful responses from 42,000
requests, with 143 ms p95 and 248 ms p99. It had zero dropped iterations,
zero usage drops, and 42,000 persisted request rows. All 41,999 upstream
calls had accounted attempts. After flush, active reservations and pending
reconciliation were both zero. Four Redis timeouts included three
settlements recovered by retries and one unexpected response.

The repeat collected 121 complete samples, with a 5.06-second maximum
sample gap and 0.077-second maximum wall-clock drift. Measurement RSS rose
from 105.3 to 118.8 MiB, file descriptors peaked at 194 and returned to 71
after flush, and the usage queue peaked at six and drained. The post-flush
RSS sample reached 242.5 MiB during accounting collection, which materializes
the run's request records. The ten-minute result applies to this Docker
host and basic mock profile. It is the highest tested passing rate, with
80 rps failing the tail-latency target.
`raw/load/closeout-sustained-70.json` includes the counters and resource
journal reference.

The supported-mode smoke exposed a fixture mismatch. At a 32-token cap,
the evaluator deliberately skips the truncation check, so mock truncation
alone cannot drive escalation. Raising the cap for automatic non-streaming
requests exercised escalation, but scripting the same rejection at both
small and medium tiers left the configured cascade without a good second
response. The supported load fixture now rejects on the small tier only
and uses the existing production evaluator. Its third smoke passed 12/12,
including three recorded escalations. The changes are limited to the new
k6 supported workload. The older comparative workload remains frozen.

The first 20 rps supported arrival window had 601 successes and 160 escalations,
but it did not exercise a cache hit. Cycling through 347 prompt IDs alternated
tenants on reuse, so the first same-tenant repeat fell outside that window. The
corrected supported profile uses 128 prompt IDs and preserves the original basic
profile. A second 20 rps window returned 601/601 successes at 161 ms p95 and
recorded 376 exact hits, 37 escalations and zero post-flush reservations. Neither
window is included in the primary cache-disabled versus enabled pairs.

### Interrupted supported soak

The second long attempt used `7d060a24cbf9640bea675355fcf34b2cef3077b9` at
20 offered rps. The journal recorded UTC jumps of about 1,037.61, 131.34
and 12.16 seconds beyond monotonic time. The run was stopped at 905
monotonic seconds with 182 saved samples and 18,197 issued requests.
k6 counted 18,180 successful responses. Peak sampled RSS was 116.3 MiB,
file descriptors peaked at 170 and the usage queue peaked at one. The
observed clock jumps invalidate continuous duration and rate qualification.
The host's Kernel-Power log recorded Modern Standby entry at 07:59:11 UTC
and exit at 08:18:41 UTC. It recorded another idle-timeout entry at
08:28:24 UTC and wake at 08:28:37 UTC. The events overlap the recorded
clock gaps. The event extract is in `raw/closeout-host-clock-events.json`.

The final database observation had 18,183 request rows, including 17,795
exact hits, 38 escalations and zero hits with provider cost. A recent
30-second slice contained 598 exact hits and no misses after the finite
request pool warmed. The next supported profile reserves every fifth
request for a unique prompt to sustain misses. The gateway's ordinary
budget reaper, restarted in the same isolated Redis namespace, cleared
the one expired budget hold found after interruption. No rate hold was
left after its TTL expired. The interrupted workload does not establish
full request-to-row accounting parity.

The journal and partial k6 files are preserved under
`raw/load/closeout-supported-soak-20.*`. The interruption audit and
reaper evidence are `raw/closeout-soak-interruption.json` and
`raw/closeout-interrupted-soak-reservations.json`. Further continuous
qualification requires a session with stable clocks.

### Guarded soak on the rebuilt image

The fresh supported preflight on
`b1bdc85ca8520c79d9993c4514899e08d7a6570c` passed 600/600 requests at
159 ms p95 with 275 exact hits, 325 misses, 66 escalations and zero
reservations after flush. This image includes both lease cleanup fixes.

The 30-minute run used 20 offered rps and stopped automatically at
900.09 monotonic seconds after a 336.68-second UTC discontinuity.
Windows logged Modern Standby entry at 15:00:53 UTC and exit at
15:06:31 UTC. Despite the temporary execution request, this session
did not qualify for continuous soak. The run had 181 complete periodic
samples, a 5.003-second maximum sampling gap and 50.28% duration coverage.
The exported k6 rate and latency belong to the interrupted run.

The run issued 17,999 requests and recorded 17,992 successes. All seven
failed outcomes were k6 transport failures with no HTTP status. The
database held 17,992 request rows and 4,984 accounted attempts, matching
the aggregate success and mock call counts. It recorded 14,008 exact hits,
3,984 misses, 1,000 escalations and zero exact hits with provider cost.
Redis recorded one timeout and one reconciliation retry. There were no
usage drops, no active reservations after flush and no pending
reconciliations at the end. The usage queue stayed at zero in the samples,
with at most one pending reconciliation and two active budget holds.

Measurement RSS ran from 105.3 to 118.3 MiB. File descriptors peaked at
169 and were 62 after flush. Post-flush RSS was 178.4 MiB during accounting
export. At five and ten minutes, separate 30-second database slices still
showed 119 misses each, with 25 and 35 escalations and two active tenants.
These measurements characterize the observed segment. A valid 30-minute
resource-stability claim requires a host that stays awake for the entire
window. See `raw/load/closeout-final-soak-20.json`,
`raw/closeout-final-soak-mix.jsonl` and `raw/closeout-last-soak-power-events.json`.

The cold C4 exact-cache retry captured a lost admission reply in the 50%
candidate arm, pair 1. The request returned `503 redis_unavailable` after 92
ms. Two outstanding keys counted after flush were the rate and budget
holds for the same request ID. The rate hold's final observed TTL was
3.3 seconds. A subsequent scan found zero holds for that tenant.
This identifies Redis committing the reservation before the gateway
received its reply. It explains the temporary accounting state without
an admission bypass or a permanent leaked reservation. The window stays
in the failure-inclusive results.

## Load, capacity and accounting

The topology B arrival-rate windows used a 50 ms mock upstream, one gateway, two tenants,
fail-closed admission, and the 25 ms Redis timeout. These are 30-second windows.
The process RSS includes the gateway and mock. Container memory also includes the k6 process.

| Offered rps | Achieved rps | Successful / issued | Dropped iterations | p95 ms | p99 ms |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 15 | 15.00 | 450 / 450 | 0 | 105 | 120 |
| 30 | 29.93 | 901 / 901 | 0 | 112 | 152 |
| 60 | 59.78 | 1,801 / 1,801 | 0 | 144 | 213 |
| 100 | 94.21 | 2,861 / 2,861 | 139 | 1,315 | 2,111 |

At 60 rps the sampled Python RSS peaked at 114.5 MiB, container memory at 149.6 MiB, and the
usage queue at two records. At 100 offered rps the respective peaks were 127.8 MiB, 160.0 MiB
and five records. Mean Python CPU over the sampled interval rose from 67.4% to 94.8% of one core.
One database connection was checked out at the busiest observed pool samples in both runs.
The data points to a saturated request-processing loop and increasing generator concurrency.
The experiment does not isolate gateway CPU from upstream simulation or show a database pool limit.

The ramp issued 5,126 requests, of which 4,987 succeeded, with 96 active reservations after the
initial usage and cache drain. There were 60 reconciliation enqueues and 29 still pending at the
last immediate sample. The separate stress ramp dropped 243 iterations, recorded 1.42% unexpected
failures, and left eight reservations at the first drain sample. The accounting gate did not pass
for these windows. A short normal-load window with zero outstanding holds is insufficient to
close the saturation finding. [Tracked load summary](load-testing.json)

The ramp repeat completed 5,293/5,293 requests and observed zero active reservations at drain.
Its p95 was 916 ms. It recorded 368 budget rebuilds. The original reservation outcome and the
repeat both remain in the qualification data.

## Gateway overhead

The completed concurrency-one windows used the same loopback upstream and capture the gateway
delta relative to direct TCP. The gateway retained configured admission, authorization, logging,
and deterministic telemetry. Intervals below use five all-success pairs per row.

| Upstream delay | Transport | Mean added latency ms | Paired 95% interval ms |
| ---: | --- | ---: | --- |
| 0 ms | JSON | +7.42 | +6.29 to +8.53 |
| 0 ms | SSE | +7.83 | +6.72 to +8.95 |
| 50 ms | JSON | +7.73 | +6.29 to +9.14 |
| 50 ms | SSE | +7.12 | +5.29 to +8.85 |

For SSE, the gateway added 7.71 ms to mean first-content latency with the zero-delay mock and
7.06 ms with the 50 ms mock. Their intervals were +6.59 to +8.83 ms and +5.30 to +8.72 ms.
These are synthetic local TCP measurements. The first sweep saved 154 windows before a
permission error on replacing the JSON report. The retry uses independent filenames and retains
the first sweep and its interrupted snapshot. [Tracked overhead summary](gateway-overhead.json)

## Horizontal scaling and recovery

Topology C runs independent gateway processes behind the same loopback round-robin proxy. The
following figures are one closed-loop window per configuration at concurrency 20 with a 50 ms mock.

| CPU affinity experiment | One gateway rps | Two gateway rps | Efficiency |
| --- | ---: | ---: | ---: |
| Increase total allowed CPUs | 92.25 | 115.59 | 62.7% |
| Same total allowed CPUs | 107.79 | 111.44 | 51.7% |

The shared proxy, provider process, Docker host and databases remained common. This comparison
demonstrates measured closed-loop behavior and does not establish sustainable replicated capacity.
The replica-stop run served 300/300 before the stop, 150/300 with the dead backend in rotation, and
300/300 after explicit removal. It found zero missing successful request IDs and zero active budget
reservations in its measured tenants. The stop phase is excluded from normal failure-rate figures.
[Tracked replica summary](scalability.json) [Tracked recovery summary](resilience-under-load.json)

## Exact cache

All five cold-start profiles ran with 1,000 requests per arm at concurrency 20 and five paired
orders. Some windows had widespread admission failures, including 870 of 1,000 requests in
the first no-repeat baseline. Redis and budget availability errors account for those failures.
The paired cost and latency interpretation requires equal successful work.

| Intended repeats | Observed hit rate | Pooled hit / miss p50, ms | All-success pairs | Call reduction in those pairs |
| ---: | ---: | ---: | ---: | ---: |
| 0% | 0.00% | — / 184.1 | 0 | — |
| 25% | 13.48% | 59.2 / 160.9 | 1 | 13.80% |
| 50% | 32.70% | 65.0 / 167.1 | 3 | 32.73% |
| 75% | 42.76% | 95.9 / 199.3 | 0 | — |
| 90% | 66.20% | 80.6 / 169.9 | 0 | — |

Observed hit rates use persisted requests from valid cache-enabled windows. The pooled p50
values use individual gateway-accounting latencies. The recorded hit rows had zero nonzero-cost
hits and zero flagged cache-control mismatches.

The data do not support a qualified five-pair cache speedup or no-repeat cost estimate. The
published window records retain unsuccessful trials, observed hit counts, cost snapshots,
and request-level cache attribution. The admission prime diagnostic isolates tenant initialization
from the cache comparison. [Tracked exact cache summary](exact-cache.json)

The first no-repeat baseline recorded 45,059 Redis budget-lock acquisition commands and
49 budget rebuilds across 1,000 issued requests. An all-success baseline window with the same
workload recorded 105 lock acquisition commands. The lock and rebuild path is a measured source
of command amplification during the failure. The observations do not establish why lock acquisition
failed to settle in that window. No production admission or timeout change was made based on this
diagnostic.

### Closeout cold-cache pairs

The C4 closeout used the frozen 1,000-request trace per arm in a fresh
Compose database. It recorded 39,998 successful requests from 40,000
issued on `d90a0241da3c0a874d4eab6b9b37565095652e8a`. The table shows
valid-window cache outcomes and failure-inclusive matched comparisons.
Latency percentiles for hits and misses pool gateway request records.

| Eligible repeats | Valid pairs / all-success pairs | Observed exact hit rate | Provider calls avoided | Hit p50 / p95 / p99 ms | Miss p50 / p95 / p99 ms | Paired mean difference ms, 95% interval |
| ---: | ---: | ---: | ---: | --- | --- | --- |
| 0% | 5 / 5 | 0% | 0% | — | 71.43 / 115.11 / 142.43 | +3.08, +1.15 to +5.00 |
| 50% | 5 / 4 | 46.28% | 46.30% | 8.87 / 34.09 / 65.31 | 72.67 / 122.11 / 152.27 | −23.82, −26.46 to −20.91 |
| 75% | 4 / 3 | 70.45% | 70.44% | 8.63 / 30.88 / 54.07 | 70.22 / 118.53 / 134.91 | −44.45, four valid pairs |
| 90% | 5 / 5 | 88.84% | 88.84% | 9.04 / 29.41 / 49.84 | 66.06 / 111.94 / 131.04 | −51.21, −54.81 to −47.65 |

No window dropped usage records or recorded provider cost on a cache hit.
The 50% and 75% profiles each had one measured Redis-unavailable response.
One separate 75% window had ten warm-up failures and remains invalid.
The 0% and 90% profiles met the five all-success pair target. Source data
and individual HTTP samples are indexed from `raw/closeout-exact-cache.json`.
There were no writer queue drops or flagged cache-control mismatches.
The repeats that missed in the valid 50%, 75% and 90% candidate windows
numbered 186, 182 and 58, respectively. An audit correlated 41,361
completion logs with request timings and found no overlap that met its
conservative provider-midpoint rule. Cache-write visibility was not
timestamped. The audit leaves those misses unresolved rather than
attributing them all to concurrent fills.

### Closeout warm-cache pairs

The warm retry used separate synthetic tenants and primed the first-generation
keys before each timed arm. All primes completed, with 21 keys in the 50%
profile and 98 in the 90% profile. Prime time and provider calls are outside
the measured window.

| Eligible repeats | Valid pairs / all-success pairs | Observed exact hit rate | Provider calls avoided | Paired mean difference ms, 95% interval |
| ---: | ---: | ---: | ---: | --- |
| 50% | 2 / 2 | 48.75% | 48.80% | −24.46, two valid pairs |
| 90% | 5 / 4 | 99.76% | 99.76% | −58.26, −61.92 to −55.58 |

All 10,000 issued requests completed successfully in the 50% matrix, but
three windows crossed the clock limit during Modern Standby and remain
invalid. The 90% profile recorded 20 Redis-unavailable responses in one
baseline window and zero active holds after every arm. Those errors
remain in the failure-inclusive comparison. The warm runs do not meet
the five all-success pair target. See `raw/closeout-exact-cache-warm.json`.

The resumed session used a bounded, process-scoped Windows system execution
request on AC power. This avoided editing power-plan settings. Manual sleep
and clock invalidation checks still apply.

## Dashboard interference

The backend HTTP reader tests kept the rollup worker enabled. At concurrency 20, two continuous
Overview readers increased paired mean proxy latency by 42.70 ms, bootstrap 95% interval 32.34–53.52 ms
over five pairs. Aggressive reads across Overview, Requests, Timeseries, Savings, and Distribution
increased it by 31.72 ms, interval 19.86–44.12 ms over five pairs. The 30-second polling profile
yielded four valid pairs and no confidence interval. These short windows capture the initial
refresh at that cadence. The measurements apply to authenticated
backend requests. The earlier Phase 11 browser estimate was +4.78 ms with interval −9.99 to +19.55 ms.
[Tracked dashboard summary](dashboard-impact.json) [Phase 11 dashboard](../../../../docs/dashboard.md)

### Closeout dashboard diagnosis

The closeout repeated each C20 reader pattern for five valid pairs in a
fresh isolated fixture. The table compares idle and loaded windows paired
within each run. The historical column is earlier evidence from a different
fixture, so the two estimates do not measure the effect of an optimization.

| Reader pattern | Historical mean change ms | Closeout paired mean change ms | Closeout 95% interval ms | Idle / loaded proxy p95 ms | Idle / loaded successful rps |
| --- | ---: | ---: | --- | --- | --- |
| Two continuous Overview readers | +42.70 | +75.05 | +57.91 to +93.03 | 294.15 / 427.01 | 86.6 / 62.6 |
| Aggressive analytics | +31.72 | +24.86 | −0.28 to +44.95 | 316.53 / 352.56 | 81.2 / 72.2 |
| Normal 30-second Overview cadence | four valid pairs | −6.82 | −20.31 to +5.10 | 294.71 / 247.51 | 89.6 / 92.2 |

Continuous Overview readers made 244 reads. Shared CPU rose from 87.3%
to 98.9% of one core, and mean sampled event-loop lag increased from
5.90 to 12.71 ms. Mean PostgreSQL pool acquisition rose from 0.013 to
0.511 ms, with at most two connections checked out at the endpoint
samples. That evidence shows contention in the shared process and
does not show exhaustion of the database pool. It cannot apportion the
latency to analytics SQL, serialization, and request scheduling.

The aggressive comparison preserved four failed proxy responses in its
idle windows. The normal-cadence windows averaged just over two seconds
and observed two initial Overview reads per loaded arm. They do not
establish the effect of repeated polling over a 30-second interval.
Neither interval containing zero establishes equivalence. No analytics
optimization was selected from this diagnosis. See
`raw/closeout-dashboard-impact.json` for pool and event-loop histograms,
Redis and resource samples, rollup ages, endpoint latencies and pair data.

## Comparative 1,000-request mixed workload

Topology B, concurrency 20, and the frozen mixed ordering. Each candidate was paired with
Basic using the same tier prices and delay bounds. The rows pool counts over valid windows
and average the reported window percentiles and RPS. Cost is mean notional USD per issued
window. Windows with different failure rates or served work cannot establish comparative
cost or latency benefits. The cascade arms also exercise a scripted rejection behavior
that the rules-only arm omits. Availability errors remain in the valid-window counts.

| Configuration | Successful / issued | Unexpected errors | Mean ms | p50 / p95 / p99 ms | Successful rps | Mean calls | Hit rate | Notional cost / savings | Mean shared CPU, one core |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: | --- | ---: |
| Direct TCP mock | 5,000 / 5,000 | 0.00% | 109.3 | 102.8 / 155.5 / 222.2 | 161.08 | 1,000.0 | — | — | 69.5% |
| Basic gateway, direct comparison control | 3,992 / 4,000 | 0.20% | 211.8 | 197.7 / 339.6 / 431.8 | 75.97 | 998.0 | 0.0% | 0.0958 / 0.0000 | 88.6% |
| Exact cache | 3,994 / 5,000 | 20.12% | 223.4 | 213.3 / 384.2 / 443.0 | 53.67 | 698.2 | 10.1% | 0.0670 / 0.0097 | 83.9% |
| Rules routing | 3,989 / 5,000 | 20.22% | 171.8 | 162.4 / 273.9 / 362.3 | 71.45 | 797.8 | 0.0% | 0.0254 / 0.0512 | 83.0% |
| Routing and cascade | 4,960 / 5,000 | 0.80% | 199.3 | 182.3 / 348.1 / 481.0 | 75.25 | 1,012.6 | 0.0% | 0.0331 / 0.0622 | 84.4% |
| Supported configuration | 4,998 / 5,000 | 0.04% | 214.7 | 202.0 / 377.9 / 476.6 | 75.00 | 922.6 | 9.8% | 0.0301 / 0.0659 | 91.1% |

Peak RSS was collected in the load and replica suites. The comparative HTTP suite recorded
shared process CPU. The direct/basic comparison yielded three all-success pairs. None of the
feature comparisons reached five all-success pairs. The table preserves measured behavior
without qualifying a 1,000-request production comparison. [Tracked comparative summary](comparative-benchmark.json)

### Closeout comparative pairs

The C4 retry used the frozen 1,000-request trace, 50 ms mock baseline,
the same tier delays and prices, and a common scripted rejection share.
It issued 50,000 requests across five pairs for each candidate and
served 49,971 expected transport responses. Basic Gateway uses the
control in the direct comparison for the table. Other paired controls
remain in the raw report. The table uses valid windows and averages
their success-conditioned latency statistics.

| Configuration | Successful / issued | Scripted rejections served | Mean / p50 / p95 / p99 ms | Successful rps | Mock calls/window | Exact hits | Notional USD/window | Peak sampled endpoint RSS, MiB | Shared CPU, one core |
| --- | ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Direct mock | 5,000 / 5,000 | 0 | 96.6 / 96.2 / 102.6 / 113.3 | 40.55 | 1,000.0 | — | — | 114.7 | 13.9% |
| Basic gateway | 4,000 / 4,000 | 0 | 114.7 / 108.2 / 152.6 / 166.7 | 32.42 | 1,000.0 | 0.00% | 0.09600 | 113.5 | 39.2% |
| Exact cache | 4,971 / 5,000 | 0 | 105.4 / 106.6 / 156.4 / 174.9 | 34.79 | 774.6 | 21.96% | 0.07436 | 124.6 | 45.7% |
| Rules routing | 5,000 / 5,000 | 1,520 | 101.6 / 92.9 / 139.0 / 155.5 | 36.55 | 1,000.0 | 0.00% | 0.03178 | 129.5 | 43.0% |
| Rules and cascade | 5,000 / 5,000 | 1,465 | 103.2 / 92.6 / 141.3 / 198.4 | 36.08 | 1,021.0 | 0.00% | 0.03332 | 132.1 | 40.5% |
| Fully configured supported | 5,000 / 5,000 | 1,465 | 98.9 / 92.5 / 146.8 / 198.6 | 37.49 | 863.8 | 15.52% | 0.02808 | 135.8 | 50.1% |

No policy rejections or usage drops were recorded. One basic warm-up
failed in the direct comparison. One exact-cache candidate arm had 29
Redis-unavailable responses and two active reservation keys at flush.
Each of those configurations has four all-success pairs. Rules,
cascade and supported each have five all-success pairs. Their paired
mean differences versus their own basic controls were −12.58 ms
(95% interval −14.09 to −11.38), −9.33 ms (−9.81 to −8.92) and
−14.04 ms (−15.77 to −12.49), respectively.

Cascade and supported averaged $0.000768 and $0.000672 in notional
cascade overhead per issued window. The mock script can return a
rejection response with valid HTTP transport. This is why the table
shows those responses separately from transport failures. No real
provider's quality or billing was measured. RSS is the maximum of the
window endpoint samples, and CPU includes the shared gateway and mock
process. See `raw/closeout-comparative-benchmark.json`, measured on
`3127888b4af339724b5af97a2ad0ea340b57c09d` before the last acquire-reply fix.

## Database scaling

Corrected isolated fixtures used real HTTP and 50 synthetic tenants. The first attempts are
retained: audit actor validation caused HTTP 500s, and then the attempt fixture omitted its
required upstream model. The corrected retry uses `actor_type=token` and fills the required
mock upstream model. Raw and rollup totals matched at each corrected size.

| Request rows | Seed s | Initial rollup s | Overview p50 ms | Timeseries p50 ms | Global requests p50 ms | Deep requests p50 ms |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10,000 | 0.28 | 5.00 | 60.0 | 66.1 | 48.2 | 48.4 |
| 100,000 | 5.00 | 34.72 | 146.0 | 183.6 | 51.7 | 52.2 |
| 1,000,000 | 48.76 | 170.18 | 312.2 | 372.3 | 51.8 | 52.0 |

At one million rows the tenant cursor plan used `ix_logs_tenant_created_id`, returned 50 rows,
and reported 0.185 ms execution in `EXPLAIN ANALYZE`. The fixture had 253,758 rollup rows,
1,000 audit rows and 50,000 attempt rows. These are one-run endpoint medians on the recorded
Windows/WSL2 Docker Desktop host. Global analytics latency rose with fixture size; the results
do not support a constant-time claim. Full query plans, endpoint distributions, aggregate
checks and rollup timings are in [database evidence](database-scaling.json).

## Soak clock and accounting

The configured 30-minute soak recorded 107,954 requests and 107,947 successful responses.
It reported seven unexpected failures, 47 dropped iterations and zero usage-record drops.
Two active reservations were present at the first post-run accounting snapshot; after the
15-second reconciliation follow-up there were zero active reservations and zero pending
reconciliations. Preserve both snapshots and the nine reconciliation retries.

The soak cannot qualify continuity or its wall-clock latency/rate. Its event timestamps span
9,288.7 seconds and include a 7,100.4-second gap, while the monotonic harness elapsed time was
1,810.4 seconds. The export contains 356 internal resource records including the post-flush
sample, and 17 external Docker snapshots. The widest monotonic resource interval was 13.26
seconds. The old sampler did not attach UTC timestamps to internal records, so they cannot
establish resource continuity across the clock gap. The run remains invalid for continuous
soak, sustainable throughput, and latency qualification. [Soak evidence](soak-test.json)

## Semantic cache

Semantic serving remains disabled in the supported configuration. The prior frozen held-out
run reported three false hits among 144 hard-negative pairs, 2.08% with a 95% Wilson interval of
0.71–5.95%. The target was at most 1%. The development-split diagnostics and synthetic provider
measurements in this phase do not amend that result. [Prior held-out evidence](../phase7a.md)

An experimental mixed C20 window recorded 859 semantic attempts and 859 semantic timeouts with
the fake embedder. This is evidence of the behavior under that workload on the tested stack.
It does not measure real embedding model latency.

Across the valid experimental candidate windows, 3,959 of 5,000 requests succeeded. Mean
successful-request latency was 337.7 ms, with mean window p50/p95/p99 of 323.4/551.8/655.4 ms.
The candidate averaged 37.44 successful rps, 720.8 mock calls, 7.1% observed cache hits, and
0.0692 notional USD per issued window. The observed cache rate includes exact hits.

## Resilience under traffic

The isolated Compose fault run used four synthetic tenants and paced traffic at 24 rps. Across
cache Redis, admission Redis, PostgreSQL, primary mock outage, provider rate limiting, slow
stream-first-chunk, and replica-stop cases, the harness recorded recovery probes and post-fault
outcomes. Cache Redis failure followed the configured fail-open path (200); admission Redis and
PostgreSQL failures returned 503 while unavailable, then recovered. Provider outage fallback
completed 115/115 requests and provider rate-limit fallback completed 114/114. The slow first
chunk case completed 16/16. Replica stop evidence is summarized above. These are expected injected
outcomes and are not mixed into ordinary unexpected-error rates.

The two-instance checks returned `[200, 429]` for both rate limit and hard budget enforcement.
Across 80 resource probe requests, file descriptors and RSS remained 33 and 111,768 KiB between
the warm and post-run samples. Ordinary accounting was 2 input and 4 output tokens with $0.00001000
notional cost; the exact hit had zero provider usage and cost and recorded $0.00001000 savings.
These checks do not resolve the separate admission lock-command amplification seen in a failed
high-load cache baseline. [Fault evidence](resilience-under-load.json)

## Routing and cascade

The C20 routing HTTP windows returned 796/1,000 successes in rules mode, 792/1,000 in
shadow mode, and 789/1,000 in ML mode. Mean successful-response latencies were
210.0 ms, 207.4 ms, and 227.8 ms. Shadow mode yielded two all-success pairs with a
mean difference of −6.97 ms. Rules and ML yielded no all-success pairs, leaving
their HTTP overhead unqualified. [Tracked routing summary](routing.json)

The C20 cascade trials used scripted rejection shares of 0%, 10%, 30%, 60%, and 100%.
These shares control responses from lower tiers. They also include requests that route
to the strongest tier or are ineligible for cascading.

| Scripted reject share | Successes in valid candidate windows | Observed escalations | Redis top-up operations |
| ---: | ---: | ---: | ---: |
| 0% | 400 / 1,000 | 0 | 0 |
| 10% | 793 / 1,000 | 8 | 8 |
| 30% | 978 / 1,000 | 25 | 25 |
| 60% | 580 / 800 | 17 | 17 |
| 100% | 596 / 800 | 51 | 51 |

The shadow candidate recorded no top-ups or escalations. System load failures limit
accept- and escalation-path latency comparisons. The aggregate report retains evaluator
time, mock usage, and discarded-response cost. Real-model quality and savings remain
Phase 12C work. [Tracked cascade summary](cascade.json)

## Closeout validation

The final local Linux suite passed 2,233 tests and skipped eight. Runtime line
coverage was 99.54%. Both offline routing tests passed. Combined coverage was
9,542 of 9,543 statements, or 99.9895%, above the unchanged 99.9808% gate. Linux strict
mypy passed for 244 source files. Ruff, formatting and OpenAPI drift checks
passed. All 18 admission-failure regressions and all 15 benchmark tooling
tests passed in the full suite. See `raw/validation/resume-final-backend.log`,
`raw/validation/resume-final-offline.log` and
`raw/validation/resume-final-combined-coverage.json`.

Dashboard lint, type checking, six unit tests, the generated API check and the
production build passed. The bundle scan checked 19 client assets. Playwright
passed four tests including accessibility and skipped two optional tests.
The failed initial Vitest worker startup during standby remains in the raw
validation logs alongside the successful retry.

GitHub Actions verified Backend CI, Dashboard and Performance smoke for
`0fb7e3f8a8e363a431357f38eb5af2e581bbcc69`, the published benchmark
report checkpoint. The local rerun used the same runtime and test source.
The validation receipt is in `raw/validation/closeout-report-hosted-checks.json`.
[Backend CI](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/50978851900)
[Dashboard](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/50978851842)
[Performance smoke](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/50978852058)

## Acceptance

| # | Criterion | Status |
| ---: | --- | --- |
| 1 | Reproducible baseline and environment | PARTIAL - environment and exact baseline are recorded; Phase 12A.2 approval is unavailable |
| 2 | Fair direct upstream comparison | PARTIAL - direct and gateway measurements exist; high-concurrency retries contain failures |
| 3 | Exact cache workloads | PARTIAL - cold 0% and 90% met five all-success pairs; 50% and 75% fell short |
| 4 | Experimental semantic performance and limitations | PARTIAL - fake-embedder performance measured; held-out safety exceeds target and real embedding latency is unmeasured |
| 5 | Routing decision and end-to-end timings | PARTIAL - 10,000 decision timings and system windows recorded; HTTP comparisons are incomplete |
| 6 | Cascade overhead and accounting | PARTIAL - scripted escalation/top-up/accounting results recorded; matched latency remains unqualified |
| 7 | Comparable 1,000-request matrix | PARTIAL - all six configurations ran; rules, cascade and supported met five all-success pairs, while exact and direct had four |
| 8 | k6 smoke, baseline, ramp, stress and spike | PARTIAL - smoke, baseline, ramp, stress and spike executed; ramp/stress failed targets |
| 9 | Sustainable throughput and saturation boundary | PASS - the basic 50 ms mock profile met the targets at 70 offered rps for ten minutes; 80 rps failed p95 |
| 10 | Long-duration resource stability | PARTIAL - the rebuilt mixed soak was clock-invalid and stopped automatically at 900.09 monotonic seconds |
| 11 | One and two replicas | PARTIAL - measured bounded windows; scaling is sublinear and not sustainable-capacity qualification |
| 12 | Database scaling to 1M rows and 50 tenants | PASS - corrected 10k/100k/1M fixtures, real HTTP endpoints, plans and aggregate parity recorded |
| 13 | Paired dashboard interference | PARTIAL - all three patterns have five valid pairs and contention measurements; normal windows capture the initial poll only |
| 14 | Resilience under sustained traffic | PARTIAL - nine dependency fault cases and replica stop/recovery measured; injected outages produced expected failures and recovery |
| 15 | No accounting, reservation, or tenant-isolation regression | PARTIAL - normal and exact-hit accounting checks passed; saturation and transient budget-lock issues remain |
| 16 | Reproducible raw artifacts and charts | PASS - the publisher regenerates summaries and charts from measured artifacts and indexes invalid runs separately |
| 17 | Full local and exact revision hosted validation | PASS - final local suites and coverage gate passed; all three hosted workflows passed on the published report checkpoint |
| 18 | Limitations and experimental features documented | PASS - semantic serving remains experimental and Phase 12C real-model claims are pending |

## Release decision

Phase 12B.2 remains provisional. A reviewed Phase 12A.2 checkpoint is still
unavailable. Redis availability bursts prevented several all-success
comparisons, and this host's standby events prevented a continuous
30-minute soak. These gaps keep the Phase 12C release handoff open.
