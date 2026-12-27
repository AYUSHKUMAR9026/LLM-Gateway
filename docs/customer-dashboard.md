# Customer dashboard

| Page | Purpose |
| --- | --- |
| `/dashboard` | Workspace overview, onboarding and usage summaries |
| `/dashboard/providers` | Connection creation, testing, masking, rotation and deletion |
| `/dashboard/models` | Eligible models, routing, cascade, cache and budget settings |
| `/dashboard/api-keys` | Create, copy once and revoke application keys |
| `/dashboard/playground` | Session-authorized single-request or conversation chat, streaming and diagnostics |
| `/dashboard/usage` | UTC usage and cost estimates |
| `/dashboard/requests` | Keyset-paginated request metadata |
| `/dashboard/cache` | Workspace cache statistics, embedding availability, rejection reasons and generation invalidation |
| `/dashboard/settings` | Profile, password, session revocation and deletion request |
| `/dashboard/integration` | Copyable integration examples |

Models can be enabled, selected as the playground default, and included in a
restricted fallback list. An empty explicit fallback list with registry fallbacks disabled prevents model fallback.
The usage page offers UTC date presets, a request timeline, provider/model
breakdowns, latency and accounted savings. Request history supports model,
provider, status and cache filters. Connection names reflect the current
connection metadata and may be unavailable after deletion.

## Mock-backed application screenshots

- [Full dashboard gallery](dashboard-gallery.md)
- [Workspace overview](images/customer-overview.png)
- [Provider connections](images/customer-providers.png)
- [Gateway API keys](images/customer-api-keys.png)
- [Streaming playground](images/customer-playground.png)
- [Usage and savings](images/customer-usage.png)

Account deletion requests suspend the user and workspace, revoke sessions
and gateway API keys, and delete provider credentials. Accounting and audit
records remain for administrator review until the operator fulfills the
deletion request under the deployment's published retention policy. The
application does not automatically purge those historical records.

Exact cache generations protect namespace invalidation. Exact-request
deletion is available to authenticated gateway keys and retains the existing
race limitation: an in-flight cache writer can repopulate the entry after
deletion. Use generation invalidation for a namespace-wide barrier.


Automatic routing now displays desired and selected tier, requested/effective reasoning, provider health, timings, attempt outcomes, and cache/accounting details. See [Phase 15 adaptive routing](phase15-routing.md) for operating the real-provider configuration.

New workspaces start with Exact caching. In Models and optimization, customers can opt into Exact + Semantic (experimental), choose semantic shadow evaluation, return to Exact, or turn caching off. Semantic capability is available by default in real mode; it can be suspended across the platform during an incident. Saved workspace preferences are retained during suspension. The feature remains experimental and similarity checks may miss equivalent prompts or accept incorrect matches. See [Phase 14.2](phase14-2-reliability.md).
