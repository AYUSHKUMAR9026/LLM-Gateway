# Customer dashboard

| Page | Purpose |
| --- | --- |
| `/dashboard` | Workspace onboarding links |
| `/dashboard/providers` | Connection creation, testing, masking, rotation and deletion |
| `/dashboard/models` | Eligible models, routing, cascade, cache and budget settings |
| `/dashboard/api-keys` | Create, copy once and revoke application keys |
| `/dashboard/playground` | Session-authorized streaming chat |
| `/dashboard/usage` | UTC usage and cost estimates |
| `/dashboard/requests` | Keyset-paginated request metadata |
| `/dashboard/cache` | Tenant, model and tag generation invalidation |
| `/dashboard/settings` | Profile, password, session revocation and deletion request |
| `/dashboard/integration` | Copyable integration examples |

## Mock-backed application screenshots

- [Workspace overview](images/customer-overview.png)
- [Provider connections](images/customer-providers.png)
- [Gateway API keys](images/customer-api-keys.png)
- [Streaming playground](images/customer-playground.png)
- [Usage and savings](images/customer-usage.png)

Account deletion requests suspend the user and workspace, revoke sessions
and gateway API keys, and delete provider credentials. Accounting and audit
records remain for administrator review. Final privacy retention and purge
policy is deployment-specific and requires further implementation.

Exact cache generations protect namespace invalidation. Exact-request
deletion is available to authenticated gateway keys and retains the existing
race limitation: an in-flight cache writer can repopulate the entry after
deletion. Use generation invalidation for a namespace-wide barrier.
