# Administrator guide for customer workspaces

The administrator console uses its own session. For local BYOK mode, start the application and create an administrator interactively with `docker exec -it gateway-byok-demo-api-1 python -m app.cli create-admin --username administrator`. Open http://localhost:3101/login. See [local startup](byok-real.md). Sign in at
`/login`. Customers use `/customer-login`.

Select Customers to list and search registered users, inspect their workspace
and email verification status, suspend or reactivate them, and inspect masked
provider connections. The existing tenant detail page provides model access,
usage, gateway key metadata and revocation. Platform-disabled provider
connections cannot be enabled by customers.

[Administrator customer management screenshot](images/dashboard-customers.png)

```mermaid
sequenceDiagram
  Admin->>Gateway: Suspend customer
  Gateway->>PostgreSQL: Suspend user and tenant, revoke sessions, write audit
  Gateway->>Redis: Publish authorization invalidation
  Application->>Gateway: Request with gateway key
  Gateway->>PostgreSQL: Read uncached BYOK authorization
  Gateway-->>Application: 403 tenant suspended
```

BYOK gateway-key authorization reads the database for new requests. Provider
attempts also recheck the current connection revision and tenant status. An
already dispatched upstream request may finish. Reactivation restores
eligible gateway key access. A customer must sign in again after suspension.

Deployment settings include registration, allowed providers and model aliases,
request/token ceilings, concurrent request ceiling, provider and gateway key counts, cache TTL ceiling,
playground and mock-mode controls. These are enforced on the backend.
Existing operator-managed tenants retain their existing configuration.

The customer workspace detail page supports narrower per-workspace policies.
Use `GET` and `PUT /admin/customers/{tenant_id}/policy` to inspect or change
provider/model allowlists, request and token ceilings, connection and gateway
key quotas, concurrency, cache TTL, and playground access. Omitted values
inherit the deployment policy. Overrides can only restrict global ceilings.

The platform does not collect provider payments. Aggregate accounting is
notional usage and cannot be treated as operator expenditure. Customer-specific
analytics use tenant filters. The Customers summary includes customer counts,
recent registrations, provider connection counts and rollup requests and
accounted cost and estimated savings by credential ownership, plus request and
failure counts by provider.
