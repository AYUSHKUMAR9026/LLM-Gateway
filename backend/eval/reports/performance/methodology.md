# Phase 12B benchmark methodology

Provisional hardening baseline `bd9ba23033d9ff5f9f6ea6444c7ba0b3187779de`. GitHub `main` contains this revision. The Phase 12A branch runs passed for this commit. There is no identifiable Phase 12A.2 review or checkpoint. Cross-process reservation recovery, top-up reconciliation, process cleanup, and several outage combinations remain open in the [hardening report](../hardening/qualification.md). The runbook inventories the harnesses and benchmark order.

## Protocol frozen before measured runs

- Run against dedicated synthetic fixtures and deterministic local providers. Use topology A for host gateway with Docker dependencies, B for all services in Compose, and C for replicas behind a local proxy. Report each topology independently.
- The HTTP runner uses the standard asyncio loop and keeps authentication, usage logging, configured admission, retries, stage timing, and default quality telemetry. Its basic mode disables cache serving, intelligent routing and cascade escalation.
- Run windows in seeded, randomized paired order. Use identical payloads and ordering within the pair, apart from intentional differences in feature or model selection. Warm connections with a separate tenant and a fixed request count. Start each measured arm with clean relevant state. Preserve all window samples, including failures.
- Require five valid pairs to compute a 95% percentile bootstrap interval with 10,000 resamples of paired window differences. Report individual differences and valid sample count. Python aggregation uses nearest rank and the k6 window report keeps the percentiles emitted by k6. Label differences between window p95s separately from pooled p95. Five pairs provide coarse uncertainty. An interval containing zero supports no equivalence claim.
- Keep latency differences for windows with failed requests as success-conditional diagnostics. Publish all-success paired latency separately, with its own pair count. Failed windows still contribute their measured outcomes to throughput and error statistics.
- Invalidate a window for incomplete work, preflight failure, generator saturation, changed configuration or fixture, or response contract mismatch. Preserve invalid windows with reason and raw samples. Valid unexpectedly failed gateway requests count against the target. Do not convert dependency timeouts into policy rejections.
- For 50 ms sustainable-load qualification, require unexpected errors below 1%, p95 at or below 250 ms, no dropped iterations or usage records, no persistent queue growth, no leaked reservations, and no resource-limit violation. Repeat the highest passing rate for at least five minutes. A missing signal leaves the target unverified.
- For the primary cache comparison require 1,000 measured requests per arm, profile-specific cache isolation and generation controls, and five valid pairs per profile. Compare matched latency and provider call counts. Warm-cache and cold-cache windows are separate. Use persisted cost snapshots when making simulated savings claims.
- For soak qualification require at least 30 minutes with resource and queue time series. For dashboard interference report paired deltas and uncertainty without an equivalence claim.
- Keep semantic serving disabled in the supported configuration. Experimental speed trials cannot change the reported held-out false-hit rate of 2.08% against a 1% target. Use no commercial providers.
- OneDrive and background resource pressure are environment warnings. Record the affected topology and limits. Do not move the checkout or change host settings. Functional runs may proceed when services are healthy.

## Workload

The manifest freezes seed, composition, and SHA-256 of each ordered request trace. `mixed` includes streaming and structured requests. The `exact-*` traces are non-streaming and carry tenant, parameter, freshness, bypass, and generation controls. The manifest describes intended repeats. Actual hits must come from the gateway. A generation marker requires the runner to finish preceding work and apply the corresponding generation barrier before continuing.
