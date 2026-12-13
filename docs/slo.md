# Gateway SLIs and SLOs

These are initial operating targets, not measured guarantees. Evaluate over a
rolling 30 days, and calibrate against the paired mock qualification before
using them for a production service commitment.
Set `PROMETHEUS_RETENTION` to at least `30d` (for example `35d`) to retain a full
30-day SLO window; the Compose default is 15 days for local use.

| SLI | Definition | Initial SLO |
| --- | --- | --- |
| Availability | 1 minus chat HTTP 5xx / all chat HTTP responses | 99.9% |
| Gateway overhead | gateway wall time minus sum of provider attempt wall times, clamped to zero | 99% <= 25 ms |
| Stream TTFT overhead | gateway first-content time minus executor upstream first-chunk time, clamped to zero | 99% <= 25 ms |

Availability recording rules select `/v1/chat/completions` in both numerator and
denominator, so health checks cannot dilute failures. Client errors and limit
refusals count as served responses; separately inspect rejection ratios.
In-process crashes and network failures require an external availability
probe; these metrics cannot observe requests that never reach the process.
The HTTP SLI also misses provider failures after streaming headers have been
sent. Inspect `llmgw_requests_total{status="error",stream="true"}` alongside it.

Gateway overhead includes authentication, routing, cache, admission, retry
backoff, evaluation, settlement and logging. Every measured retry, fallback and
cascade provider attempt is subtracted. It is wall time, not CPU time, and is
measured through ASGI completion, which can include post-response settlement.
HTTP duration includes streaming completion; compare TTFT separately.

TTFT measurements use different upstream first-chunk and gateway first-content
boundaries. Empty metadata chunks can inflate the difference. Cached streams
have no upstream TTFT and do not contribute to the overhead histogram.

Availability uses an error budget of 0.001 and overhead latency uses 0.01. Fast
burn alerts require both 1-hour and 5-minute windows above 14.4 times budget.
Slow burn requires both 6-hour and 30-minute windows above 6 times budget.
Recording rules avoid repeatedly calculating expensive quantiles. A separate
p95 overhead alert at 25 ms is an early warning, not the percentile definition
of the latency SLO. TTFT overhead is displayed for investigation; its burn-rate
alerts are deferred until enough streaming traffic is qualified.

Start with provider/circuit panels for availability; stage, Redis, pool, queues,
GC and event-loop panels for overhead. A good p95 loop lag does not exclude a
rare long GC pause: inspect the count above the 100 ms GC bucket too.
