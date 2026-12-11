# Phase 7A scheduling findings

The estimator and circuit changes fix reproducible accounting and recovery bugs.
They do **not** establish that this host can finish most lookups under sustained
HTTP load. Read `phase7a.md` for the final same-session measurements and failures.

| Hypothesis | Evidence and change | Limit of the conclusion |
| --- | --- | --- |
| Batch latency applied per text | The old queue observed an entire batch as one sample. A deterministic test feeds 80 ms for eight texts and now observes 10 ms/text. | Correct units alone do not predict contention-dependent service time. |
| Outliers poison admission | A median window and clipped EWMA resist an 8,000 ms batch in the fake-clock test. Abandoned batches remain measured but do not update the estimator. Idle recovery probes can recover from an initially poisoned estimate. | Ignoring abandoned work avoids poisoning but can underestimate a persistently overloaded host. Running work still occupies worker slots. |
| Circuit becomes stuck open | Previously, capacity sheds counted as failures. They now release probe tickets; the default cooldown is fixed at 100 ms rather than exponential. Fake-clock tests cover repeated failures, multiple successful probes and open-time accounting. | A closed infrastructure circuit does not imply enough model capacity. |
| Window/cancelled work counted twice | Admission overlaps the batch window with worker availability and filters cancelled/expired queued requests. Tests cover expired work and probe limits. | In-flight inference cannot be forcibly stopped by cancelling an async waiter. |
| Stage budgets too tight | Embedding/vector ceilings changed from 40/35 ms to 120/50 ms. The overall deadline stays 150 ms, including exact Redis access. | Larger sub-budgets cannot resolve scheduling stalls; they are ceilings, not additive allocations. |
| Two workers are too few | Auto-sizing now uses available CPU affinity/cgroup capacity, reserves one CPU, accounts for intra-op threads and caps at 32. This host exposes 18 CPUs, yielding 17 workers. The archived alternating direct C5 worker control measured approximately 92–96 texts/s with 17 workers versus 105–112 with one. | More workers did not improve this workload. Automatic CPU sizing is an upper resource bound, not a proven throughput optimum. |

The prior sustained C5 run completed only 26/1,000 lookups. Its final measured
per-text samples reached roughly 287–604 ms, while its EWMA was about 80 ms/text;
644 abandoned batches were excluded from estimator updates. The guard remained
closed. Thus circuit recovery was fixed, but concurrent inference and abandoned
work remained a bottleneck. The worker control bypassed admission and used only
100 UUID texts per trial; it cannot isolate all causes of HTTP-path slowdown.

An initial review reproduction overlapped other validation work and is retained
only as a diagnostic (`review-c5*.json`), not as qualification evidence. Its worker
inspection observed one Torch intra-op thread on the loader and all sampled
workers, so unbounded Torch intra-op settings were not demonstrated as the cause.

Final qualification runs execute after the regression suite, without concurrent
tests. Raw files in `step0-final/` contain six 1,000-request before/after probes
and five alternating 200-request pairs for each latency comparison. CPU/OS
contention from unrelated host applications is not controlled. The 10 ms
scheduling margin is an acceptance check, not a hard real-time guarantee.

`step0/`, `step0-initial-90ms/`, `step0-poisoned-estimator/` and
`invalid-model-permissions/` preserve earlier attempts, including failures and
incomplete paired runs. They must not be substituted for final evidence.

No matching rule or dev selection was adjusted after held-out evaluation.
The predeclared 0.95 runtime fallback is retained because the 0.82 frozen
selection missed the held-out false-hit target. Do not infer that the fallback
has passed a separate held-out evaluation.
