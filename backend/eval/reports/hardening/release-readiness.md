# Gateway v1.0 release readiness

The closeout builds on `6d834c2905535d25cbc463df6a54fa3c90a85791`, which includes Phase 12A at `bd9ba23033d9ff5f9f6ea6444c7ba0b3187779de`. The Phase 11 reference is `4ff5aec18b1bd1820bf66ee756661e9d2ee02cf9`. Remote `main` already contained Phase 12A when the closeout started. The phase reports describe evidence for individual revisions. [Closeout progress](closeout-progress.md)

## Supported scope

- OpenAI-compatible chat and streaming, tenant API keys and model allowlists, fail-closed Redis admission in production Compose, RPM and TPM limits, monthly budget thresholds, bounded mock retries and fallback, deployment balancing, exact caching and generation invalidation.
- An operator console with admin sessions, audit, usage and savings views, rollups, and a single-host Compose deployment. Usage and quality records are best effort. Provider charges that are unavailable to the gateway remain unknown. Values inferred without provider usage are estimates.
- Rules-based routing and bounded cascades have mock and fixture coverage. Scope real-provider quality, cost, streaming behavior, and judge agreement separately before relying on them in production.

## Experimental scope

- Semantic cache serving remains opt-in. Its held-out false-hit rate was 2.08% versus a maximum target of 1%. Keep semantic serving off for the supported release profile. [Semantic evaluation](../phase7a.md)
- ML routing is unqualified. The bootstrap artifact and offline fixture results do not establish real-provider routing quality. Real-model evaluation also remains due for cascade decisions, paid judges, and interoperability. [Routing qualification](../routing/qualification.md) [Cascade qualification](../cascade/qualification.md)
- Historical performance results are experimental, synthetic and hardware-specific. Performance qualification is **deferred: developer measures manually**. The release branch runs deterministic performance-tooling tests and manifest verification in CI. Experimental k6 and paired workloads remain available in the original workflow for other branches. [Historical performance report](../performance/qualification.md)

## Remaining limits and release gates

| Risk | Evidence | Release consequence |
| --- | --- | --- |
| High | Fail-closed Redis admission did not double debit or bypass policy in the tested ambiguous paths. Two gateways agreed on RPM, TPM, budget rejection, threshold overshoot, exact cache and dashboard totals. The joint accounting receipt is incomplete across the experimental semantic, judge, cascade and stream/disconnect paths. | A security or accounting correctness defect blocks release. Joint accounting qualification remains partial. |
| High | Container scans still report residual Debian findings, and scanner coverage and upstream support are specific to the inspected images. | Production certification remains blocked by residual vulnerabilities and deployment-specific exposure review. |
| High | Local final validation passed, but exact-SHA hosted workflows have not yet run. | Hold RC and release until push and hosted CI verification. |
| High | A Compose configuration inspection emitted values from the local `.env` in tool output. No provider request was made. | Treat any real provider credentials in that file as exposed and rotate them through their providers before further use. The mock demo now selects a credential-free `.env.demo`. |
| Medium | Historical Redis availability bursts and an earlier default-timeout 503 could not be reproduced in the targeted run. One earlier request has evidence of a committed reservation and lost reply. | An availability limitation. The production policy intentionally rejects ambiguous admission. |
| Medium | Graceful API restart, missed publications, blocked usage queue and interrupted rollup transaction were observed in isolated synthetic probes. Queue saturation persisted 3 of 12 requests and dropped 9; rollup backfill recovered without duplicate batches. | Failures can lose best-effort records. Keep availability and durability claims within the demonstrated cases. |
| Medium | Request-scope deletion can race a store. Use a tenant, model or tag generation bump for a barrier and wait for propagation. | Documented consistency limit. |
| Medium | Real-provider and real-model evaluation is still required for production use. | Keep semantic serving and ML routing out of the supported profile. |

The fresh scan reduced Debian API findings from the reported 2 critical / 71 high baseline to 0 critical / 51 high on Trixie. The Alpine dashboard image reported 0 compared with the Debian baseline of 1 critical / 9 high. Findings without a fixed version remain in the scan receipt. Package presence alone does not prove exploitability, and scanner output alone does not prove reachability; the security report maps runtime packages and exposure. This does not certify production security.

This is an isolated, mock-backed portfolio release profile. Production deployment needs separate TLS and network review, secrets management, image review, provider qualification and recovery testing on its intended infrastructure. Use non-root containers, keep data services and metrics unpublished, restrict administrative routes to the operator network, and validate filesystem restrictions with the chosen image and mounts. [Production deployment](../../../../docs/production-deployment.md) [Gateway security](../../../../docs/security.md) [Operations runbook](../../../../docs/operations-runbook.md)

## Original Phase 12A acceptance

| # | Original criterion | Status | Evidence and source revision | Remaining scope and release effect |
| ---: | --- | --- | --- | --- |
| 1 | Phase 11 merged and checkpointed | PASS | Ancestry from `4ff5aec`, tag `phase-11-complete`, remote main at `bd9ba23`. | Verified checkpoint. |
| 2 | Previous qualification gaps inventoried | PASS | [Previous audit](previous-phase-audit.md) at `bd9ba23`; this closeout revisits the open reliability items. | Performance qualification deferred: developer measures manually. |
| 3 | Tenant isolation and authentication | PARTIAL | [Two gateway and pub/sub observations](closeout-accounting-probe.json) at `ac0a6d6` and [revocation](closeout-failure-probe.json) at `39c43cb`. | Cross-instance cache and admin denial proved for the selected tenants. The exhaustive authorization and judge-policy matrix is open. A defect blocks release. |
| 4 | Production secret and input validation | PARTIAL | Phase 12A configuration, ingress and boundary regressions at `bd9ba23`. [Qualification](qualification.md) | Exhaustive field boundaries remain open. A production validation defect blocks release. |
| 5 | Concurrent admission, reservation and settlement | PARTIAL | [Fault replay and pool coverage](qualification.md) at `de4bfc4`; [two-instance threshold pairs](closeout-accounting-probe.json) at `ac0a6d6`. | Joint top-up and cross-process recovery under outage remain unverified. A correctness defect blocks release. |
| 6 | Provider failure, fallback and circuit breaker | PARTIAL | Mock provider and fallback in the [accounting probe](closeout-accounting-probe.json) at `ac0a6d6`, and component tests. | Full transport grid and timed circuit recovery on an external provider remain open. |
| 7 | Infrastructure failure and recovery | PARTIAL | [Failure matrix](failure-matrix.json) and [graceful restart probe](closeout-failure-probe.json) at `39c43cb`. | Dependency-outage saturation and real worker interruption still lack joint end-to-end evidence. |
| 8 | Resource cleanup and graceful shutdown | PARTIAL | [Mixed cleanup sample](closeout-resource-check.json) on the `39c43cb` application code and [graceful drain](closeout-failure-probe.json). | No stuck tasks, queues, or slots were observed. One bounded observation leaves an RSS plateau and cannot establish long-run behavior. |
| 9 | Accounting and savings | PARTIAL | [Accounting receipt](accounting-verification.json) at `ac0a6d6` and unit fixtures. | Joint layered evidence remains incomplete for specific scenarios. A defect blocks release. |
| 10 | Migration and backup/restore | PARTIAL | [Populated round trip](migration-roundtrip.json) at `bd9ba23`, [isolated archive restore](closeout-accounting-probe.json) at `ac0a6d6`, and Trixie migration and pgvector smoke. | Broader historical fixtures remain open. Scale qualification deferred: developer measures manually. |
| 11 | Production-oriented configuration and smoke | PASS | Production profile on the isolated mock stacks at `ac0a6d6` and `39c43cb`. [Deployment](../../../../docs/production-deployment.md) | Single-host smoke scope. Public deployment certification remains a separate gate. |
| 12 | Failure metrics and representative alerts | PASS | [Live RedisFailOpen alert](live-alert.json) at `bd9ba23` and [default-timeout metrics](closeout-redis-probe.json) at `de4bfc4`. | Representative alert verified at that revision. Production alert delivery requires deployment-specific validation. |
| 13 | Backend and frontend regression | PASS | [Final local validation](phase12c-validation.json): 2,240 backend passes, 8 skips, 2 offline routing tests, 6 dashboard unit tests, 5 Playwright console tests, and successful lint, type, build, OpenAPI and bundle checks. | Local validation passed. Hosted exact-SHA CI remains criterion 14. |
| 14 | Final local and hosted CI | PARTIAL | [Final local validation](phase12c-validation.json) passed full backend and dashboard checks, but exact-SHA hosted workflows are not yet verified. | Blocks release until exact final SHA is pushed and all hosted workflows complete successfully. |
| 15 | Experimental and real-model requirements | PASS | Prior [audit](previous-phase-audit.md) at `bd9ba23` and this report. | Experimental features remain outside the supported profile. Real-provider and real-model evaluation is still required. |
