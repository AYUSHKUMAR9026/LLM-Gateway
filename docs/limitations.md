# Limitations

This is a portfolio project, hardened, not security-certified. See the [security design](security.md) and [release readiness report](../backend/eval/reports/hardening/release-readiness.md) for deployment and residual package findings.

- Semantic cache serving and ML routing are experimental and opt-in. Local real BYOK enables the platform capability for customer opt-in. The production supported profile should keep experimental serving disabled. Real-provider routing and cascade behavior have pending qualification.
- Cascading applies only to eligible non-streaming automatic requests. Deterministic checks can miss plausible but wrong outputs. The optional provider judge has its own cost, privacy implications and failure modes.
- Hard budgets gate admission. An admitted request can settle above the threshold. A failed attempt with unavailable provider usage has unknown cost. Mock and notional values are estimates or fixtures.
- Cache request deletion can race a store. Tenant, model and tag generations provide a replacement namespace. Authentication, invalidation and analytics have bounded propagation or refresh paths subject to their dependencies and settings.
- Usage and quality queues are best effort. Breakers are per process. Dashboard analytics can lag ingestion.
- The client contract covers the documented chat, streaming and model listing surface. See [API reference](api.md) for the supported contract.
- Deployment capacity, long soaks, security certification and performance targets require qualification in the intended environment. See the [evidence index](evidence-index.md).
