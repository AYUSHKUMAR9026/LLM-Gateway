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
close the saturation finding. [Load evidence](raw/load/)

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
[Replica evidence](raw/scalability.json) [Recovery evidence](raw/resilience-under-load.json)

## Exact cache

All five cold-start profiles ran with 1,000 requests per arm at concurrency 20 and five paired
orders. Some windows had widespread admission failures, including 870 of 1,000 requests in
the first no-repeat baseline. Redis and budget availability errors account for those failures.
The paired cost and latency interpretation requires equal successful work.

| Intended repeat share | Paired windows with both arms at 1,000 successes | Mean provider-call reduction in those pairs |
| ---: | ---: | ---: |
| 0% | 0 | — |
| 25% | 1 | 13.80% |
| 50% | 3 | 32.73% |
| 75% | 0 | — |
| 90% | 0 | — |

The data do not support a qualified five-pair cache speedup or no-repeat cost estimate. The
published window records retain unsuccessful trials, observed hit counts, cost snapshots,
and request-level cache attribution. The admission prime diagnostic isolates tenant initialization
from the cache comparison. [Exact cache evidence](raw/exact-cache.json)

## Dashboard interference

The backend HTTP reader tests kept the rollup worker enabled. At concurrency 20, two continuous
Overview readers increased paired mean proxy latency by 42.70 ms, bootstrap 95% interval 32.34–53.52 ms
over five pairs. Aggressive reads across Overview, Requests, Timeseries, Savings, and Distribution
increased it by 31.72 ms, interval 19.86–44.12 ms over five pairs. The 30-second polling profile
yielded four valid pairs and no confidence interval. These short windows capture the initial
refresh at that cadence. The measurements apply to authenticated
backend requests. The earlier Phase 11 browser estimate was +4.78 ms with interval −9.99 to +19.55 ms.
[Dashboard evidence](raw/dashboard-impact.json) [Phase 11 dashboard](../../../../docs/dashboard.md)

## Semantic cache

Semantic serving remains disabled in the supported configuration. The prior frozen held-out
run reported three false hits among 144 hard-negative pairs, 2.08% with a 95% Wilson interval of
0.71–5.95%. The target was at most 1%. The development-split diagnostics and synthetic provider
measurements in this phase do not amend that result. [Prior held-out evidence](../phase7a.md)

## Acceptance

| # | Criterion | Status |
| ---: | --- | --- |
| 1 | Reproducible baseline and environment | PARTIAL — environment captured and hardening approval unavailable |
| 2 | Fair direct upstream comparison | PARTIAL — initial host probe and Compose smoke captured |
| 3 | Exact cache workloads | FAIL — matrix ran and no profile met the all-success paired target |
| 4 | Experimental semantic performance and limitations | PARTIAL — prior safety result retained and runtime diagnosis pending |
| 5 | Routing decision and end-to-end timings | NOT RUN — tools available |
| 6 | Cascade overhead and accounting | NOT RUN — tools available |
| 7 | Comparable 1,000-request matrix | NOT RUN — tools available |
| 8 | k6 smoke, baseline, ramp, stress and spike | FAIL — functional profiles ran and ramp/stress exceeded limits |
| 9 | Sustainable throughput and saturation boundary | PARTIAL — short-window pass at 60 rps and failure at 100 rps |
| 10 | Long-duration resource stability | NOT RUN — scheduled |
| 11 | One and two replicas | PARTIAL — bounded windows with both CPU affinity configurations |
| 12 | Database scaling to 1M rows and 50 tenants | PARTIAL — initial fixtures failed audit response validation and corrected runs are pending |
| 13 | Paired dashboard interference | PARTIAL — backend read pairs measured and UI cadence has four valid pairs |
| 14 | Resilience under sustained traffic | PARTIAL — replica loss and manual removal measured |
| 15 | No accounting, reservation, or tenant-isolation regression | FAIL — unresolved outstanding reservations after ramp and stress |
| 16 | Reproducible raw artifacts and charts | PARTIAL — artifacts captured and publication pending |
| 17 | Full local and exact revision hosted validation | PARTIAL — intermediate revision green and closeout pending |
| 18 | Document limitations and experimental features | PASS |
