# LLM Gateway

Self-hosted chat routing, tenant controls, and visibility behind an OpenAI-compatible API.

[![CI](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/workflows/ci.yml)
[![Dashboard](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/workflows/dashboard.yml/badge.svg)](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/workflows/dashboard.yml)

The gateway gives applications one API for chat across configured model providers. Operators manage tenant keys, model access, limits, retries and fallback in one place. A deterministic mock stack exercises those paths without external model calls.

## Supported vs Experimental

| Status | Features |
| --- | --- |
| Supported | Chat completions and SSE streaming, model listing, OpenAI, Gemini, Groq and mock adapters. |
| Supported | Tenant keys and model allowlists, rate limits, soft budget warnings, hard admission thresholds and request accounting. |
| Supported | Retries, deployment balancing and circuit breakers, ordered fallback, exact caching and generation invalidation. |
| Supported | Rules routing and optional deterministic cascade on eligible non-streaming automatic requests. |
| Supported | Admin console, security sessions, request history, rollups, logs and Prometheus metrics. |
| Experimental | Semantic cache serving and ML routing, both opt-in. Provider judge and real-provider cascade quality await qualification. |

## Architecture

```mermaid
flowchart LR
  Client[OpenAI-compatible client] --> API[FastAPI gateway]
  Browser[Admin browser] --> BFF[Next.js dashboard BFF]
  BFF --> API
  API --> Providers[Provider adapters or MockProvider]
  API --> Limits[(Redis limits and reservations)]
  API --> Exact[(Separate Redis exact cache)]
  API --> Postgres[(PostgreSQL, optional pgvector)]
  Postgres --> Rollups[Analytics rollups]
  API --> Prom[Prometheus and Grafana]
```

```mermaid
flowchart TD
  Request[Chat request] --> Auth[Authenticate and authorize]
  Auth --> Route[Resolve model or select an eligible tier]
  Route --> Admit[Apply limits and reserve]
  Admit --> Cache{Eligible cache hit?}
  Cache -->|Yes| Settle[Settle and record usage]
  Cache -->|No| Execute[Execute with bounded retries and fallback]
  Execute --> Quality{Eligible for quality cascade?}
  Quality -->|No| Settle
  Quality -->|Yes| Evaluate[Evaluate, optionally run next tier]
  Evaluate --> Settle
  Settle --> Response[Complete response or finalize the stream]
```

See the [architecture guide](docs/architecture.md) and [decision records](docs/adr/).

## Quickstart

From a clean clone with Docker Compose running on Linux containers, run the following from the repository root in Bash. The first build depends on image downloads. Allow about ten minutes for setup on a typical development machine as a planning estimate.

```bash
bash scripts/quickstart.sh
bash scripts/smoke-demo.sh
```

The smoke checks API and dashboard health and runs the OpenAI Python client against the mock registry using a disposable tenant. Docker supplies the client runtime. See the [demo guide](docs/demo-guide.md) for equivalent PowerShell startup commands and an operator walkthrough. To sign in at [localhost:3100](http://localhost:3100), first create a local administrator using the guide's interactive command.

```bash
docker compose -p gateway-demo --env-file .env.demo -f docker-compose.yml -f compose.demo.yml --profile dashboard down
```

## Local customer BYOK

With Docker Desktop running and the existing BYOK images available, switch
between real provider execution and the scripted demo from PowerShell.

```powershell
.\scripts\start-real.ps1
.\scripts\start-demo.ps1
```

Both commands reuse the customer database and apply migrations before starting
the dashboard at <http://localhost:3101/welcome>. See the
[real-provider guide](docs/byok-real.md) for existing credential recovery,
the dashboard mode indicator, and manual Gemini testing.

## Screenshots

![Admin overview with synthetic demo data](docs/images/dashboard-overview.png)

The [dashboard guide](docs/dashboard.md#screenshots) shows the other views.

## Results

The [evidence index](docs/evidence-index.md) identifies the reports, tested environments, sample sizes and qualification limits. Mock-provider costs and savings are notional.

## Limitations and roadmap

This is a portfolio project, hardened, not security-certified. Hard budgets gate admission and can overshoot at settlement. Usage telemetry is best effort. See the [limitations](docs/limitations.md) and [security design](docs/security.md).

The customer portal supports BYOK exact caching and self-service experimental local semantic matching. See [Phase 14 cache investigation, configuration and demonstration](docs/byok-cache.md), [Phase 14.1 verified semantic equivalence](docs/phase14-1-semantic.md), [Phase 14.2 Redis reliability and self-service caching](docs/phase14-2-reliability.md), and [Phase 15 adaptive routing and provider recovery](docs/phase15-routing.md). Semantic cache serving requalification and long soak testing remain future work.

## Tech stack and project structure

| Path | Contents |
| --- | --- |
| [backend/](backend/) | FastAPI, Pydantic, async SQLAlchemy, Alembic, provider adapters and backend tests. PostgreSQL stores records and Redis handles limits and exact cache. |
| [dashboard/](dashboard/) | Next.js, React and TypeScript operator console and server-side BFF. |
| [docs/](docs/) | Architecture, API, configuration, deployment and runbooks. |
| [examples/](examples/) | OpenAI Python client examples and the mock registry. |
| [observability/](observability/) | Prometheus rules and Grafana dashboards. |
| [backend/eval/reports/](backend/eval/reports/) | Historical qualification artifacts. |

## Testing

Run `make lint typecheck` from the root. The [contribution guide](CONTRIBUTING.md) covers test database setup, `make test-docker`, and dashboard checks. See [API](docs/api.md), [configuration](docs/configuration.md), [operations](docs/operations-runbook.md), and the [design comparison](docs/comparison.md) for more detail.

## License

[MIT](LICENSE). See the [third-party dependency inventory](docs/third-party-licenses.md) and [changelog](CHANGELOG.md).
## Self-service BYOK (Phase 13 feature branch)

The new customer workspace supports registration, email verification, encrypted
provider connections, customer-owned gateway keys and a session-authorized
playground. See [self-service onboarding](docs/self-service-onboarding.md),
[BYOK architecture](docs/byok-architecture.md), [customer dashboard](docs/customer-dashboard.md)
and [Phase 13 progress](docs/phase13-progress.md) for implementation and validation status.
