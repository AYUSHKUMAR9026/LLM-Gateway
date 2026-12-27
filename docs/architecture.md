# Architecture

The [system architecture and request flow](../README.md#system-architecture) present the current self-service gateway. The customer dashboard and administrator console use separate session boundaries through the Next.js server-side proxy. BYOK authorization, connection discovery, tenant-scoped credentials and cache compatibility are described in [BYOK architecture](byok-architecture.md).

The real BYOK profile uses local CPU embeddings with pgvector, adaptive rules, automatic reasoning and per-connection health. Read [adaptive routing](phase15-routing.md) and [caching](byok-cache.md).

## Request path

```mermaid
sequenceDiagram
  participant Client
  participant API as FastAPI gateway
  participant Auth as Tenant auth and limits
  participant Cache as Exact cache
  participant Router as Rules router
  participant Executor as Provider executor
  participant Provider as Provider adapter
  participant DB as PostgreSQL
  Client->>API: POST /v1/chat/completions
  API->>Auth: Authenticate key
  Auth-->>API: Tenant context
  API->>Router: Resolve explicit model or tenant-enabled auto route
  Router-->>API: Eligible alias and route decision
  API->>Auth: Atomically admit RPM, TPM and budget
  Auth-->>API: Reservation
  API->>Cache: Lookup exact key when tenant policy allows
  alt cache hit
    Cache-->>API: Stored response and original accounting snapshot
  else eligible miss
    API->>Executor: Request with deadline and reservation
    Executor->>Provider: Call adapter, retry eligible failure, then fallback
    Provider-->>Executor: Response, stream, or provider failure
    Executor-->>API: Result and provider-attempt usage
    API->>Cache: Queue eligible exact cache write
  end
  API->>DB: Persist request accounting and asynchronously queued detail
  API-->>Client: OpenAI-compatible result or SSE stream
```

The request path is asynchronous. Admission and budget reservation are fail closed in the production Compose profile. Settlement and reservation identities are server generated. Usage details and some monitoring records use bounded best-effort queues, so outage recovery is not lossless.

The [architecture decisions](adr/) describe the design tradeoffs. The [evidence index](evidence-index.md) links to the scenarios used to validate them.

## Services and data

| Component | Responsibility |
| --- | --- |
| FastAPI | OpenAI-compatible endpoints, tenant/admin APIs, validation, middleware and metrics |
| Provider adapters | OpenAI, Gemini, Groq and deterministic mock request/response normalization |
| Redis admission | RPM/TPM buckets, budget reservations and settlement receipts with persistence in the production profile |
| Redis cache | Evictable exact response data, generation snapshots and ephemeral cache state |
| PostgreSQL | Tenants, hashed API keys, admin sessions, request and attempt detail, audit, rollups and optional vector rows |
| Next.js console | Server-rendered customer and admin views and same-origin mutation proxy with CSRF and HttpOnly session handling |
| Prometheus and Grafana | Metrics scraping, alert rules and provisioned dashboards |

Redis and PostgreSQL are single-host services in the provided Compose configurations. The application contains multiple request workers and shared state mechanisms, but HA, regional failover and a public deployment topology are not certified here.

## Routing and cache boundaries

Explicit model requests resolve a configured alias. Automatic routing filters aliases by tenant allowlist, context and capabilities, then uses the configured rules engine unless a tenant explicitly opts into unqualified ML routing. The optional quality cascade applies only to eligible non-streaming automatic requests. It uses deterministic checks, bounded escalation and atomic reservation top-up. A judge is optional and disabled by default.

Exact cache keys include tenant, model and request policy identity. Generation invalidation makes entries unreachable across workers without scanning every key. Physical cleanup is best effort. Exact-request deletion has a race with an in-flight or queued write. Semantic cache uses pgvector and is experimental, opt in, and disabled by default.

## Observability and accounting

The gateway emits bounded-cardinality Prometheus metrics and structured logs. Request rows separate requested/resolved models, provider attempts, cache outcomes, cascade steps and judge calls. Rollups report recorded actual cost and compare it to a notional baseline. Missing upstream token usage is estimated or unknown according to the field's source; it is never evidence that an upstream charge was zero.

Monthly hard budgets use threshold admission semantics. An admitted request can overshoot the configured threshold when it settles. Usage and quality detail may be dropped during a dependency outage before persistence.

## Deployment profiles

`docker-compose.yml` is the local development profile, `compose.production.yml` is the production-oriented single-host profile, and `compose.performance.yml` is isolated synthetic measurement infrastructure. Use [production deployment](production-deployment.md) for secrets, image, TLS, network and filesystem restrictions. Production certification requires a separate environment-specific review.

## Technology stack

Python 3.12 with FastAPI, Pydantic, SQLAlchemy async, Alembic, PostgreSQL, pgvector and Redis; Node.js 26, Next.js, React, TypeScript and Playwright; Docker Compose, Prometheus and Grafana.
## Phase 13 customer boundary

The customer identity and provider connection path is described in
[BYOK architecture](byok-architecture.md). It extends the existing tenant
entity, gateway execution pipeline, cache and accounting. See
[Phase 13 progress](phase13-progress.md) for qualification status.
