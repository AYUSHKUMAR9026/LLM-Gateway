# BYOK architecture

Existing tenants retain operator credential mode. Registered customer workspaces
are created with BYOK credential mode, empty allowed models and conservative
rate limits.

```mermaid
flowchart LR
  Browser --> CustomerSession[Customer session cookie]
  CustomerSession --> Membership[Verified owner membership]
  Membership --> CustomerAPI[Customer workspace APIs]
  AdminBrowser --> AdminSession[Admin session]
  AdminSession --> AdminAPI[Admin APIs]
  Application --> Key[Gateway key hash verification]
  Key --> Tenant[Authenticated tenant]
  Tenant --> Execution[Gateway pipeline]
```

```mermaid
sequenceDiagram
  Browser->>Backend: Email and password
  Backend->>Redis: Rate limit
  Backend->>PostgreSQL: Read customer identity
  Backend->>Backend: Argon2id verification
  Backend->>PostgreSQL: Store session hash and expiry
  Backend-->>Browser: HttpOnly session cookie
  Browser->>Backend: Authenticated customer request
  Backend->>PostgreSQL: Verify session, owner membership and tenant status
```

```mermaid
sequenceDiagram
  Application->>Gateway: Bearer gateway key
  Gateway->>PostgreSQL: Lookup key prefix and tenant
  Gateway->>Gateway: Compare key hash, status and expiry
  Gateway->>PostgreSQL: Read enabled verified connections
  Gateway->>Gateway: Intersect available models with permissions
  Gateway-->>Application: Authorize eligible request
```

```mermaid
flowchart TD
  Tenant[Authenticated BYOK tenant] --> Connections[Verified enabled tenant connections]
  Catalog[Server model registry] --> Intersection[Eligible deployment intersection]
  Policy[Platform and workspace model permissions] --> Intersection
  Connections --> Intersection
  Intersection --> Scope[Request-scoped gateway]
  Scope --> Adapter[Shared HTTP pool with request-specific authorization]
```

Connections are fetched at authentication time and rechecked immediately before
each upstream attempt. Provider adapter instances carry authorization only for
that attempt and share the application HTTP transport. The credential
configuration fingerprint versions cache lookups. BYOK has its own passive health
store keyed by connection identity and revision. Operator deployments remain
independent. BYOK uses adaptive rule-based routing, automatic reasoning, and Off, Exact, semantic shadow and experimental semantic serving modes. See [the current routing policy](phase15-routing.md). Exact is the default for new workspaces, with self-service semantic opt-in and a platform-wide emergency switch. Concurrency leases, rate admission and budget enforcement use Redis; BYOK leases run on the existing dedicated Redis I/O worker with idempotent recovery. See [BYOK cache architecture and qualification](byok-cache.md) and [Phase 14.2](phase14-2-reliability.md). Optional
LLM judging is disabled.

```mermaid
flowchart TD
  Request --> Concurrency[Reserve BYOK concurrency lease]
  Concurrency --> Resolve[Resolve eligible model and reasoning]
  Resolve --> Admission[Redis rate and budget admission]
  Admission --> Cache[Exact and eligible semantic cache lookup]
  Cache -->|hit| Response
  Cache -->|miss| Selector[Eligible deployment selection]
  Selector --> Credential[Recheck and decrypt connection]
  Credential --> Upstream[Provider adapter]
  Upstream --> Quality[Evaluation and eligible cascade]
  Quality --> Response
  Response --> Settlement[Usage logging and settlement]
```

```mermaid
flowchart LR
  Primary[Tenant primary connection] -->|retryable failure| Retry[Bounded retry]
  Retry -->|unavailable| Backup[Eligible same-tenant connection or fallback model]
  Backup -->|success| Result
  Backup -->|exhausted| Error[Sanitized error]
```

The playground uses a revoked, internal accounting identity with no usable
gateway credential. It executes the normal chat handler and the same
admission, caching, execution, settlement and usage middleware.

```mermaid
flowchart LR
  Admission --> Reservation[Redis reservation]
  Provider[Reported or estimated tokens] --> Prices[Configured model prices]
  Prices --> Settlement
  Reservation --> Settlement
  Settlement --> Logs[Request metadata]
  Logs --> Rollup[Hourly tenant rollups]
  Rollup --> Usage[Accounted costs and notional savings]
```

These figures estimate model usage. Provider invoices and free-tier allowances
are external to the gateway.


For health-aware BYOK policy, automatic reasoning, adaptive attempt budgets, and fallback cache identity, see [Phase 15 routing and recovery](phase15-routing.md).
