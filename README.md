# LLM Gateway

**Intelligent AI Infrastructure for Model Routing, Semantic Caching and Cost Optimization.**

LLM Gateway is a self-hosted, self-service, multi-tenant AI gateway. Applications use one OpenAI-compatible REST API while the gateway selects eligible models, adapts reasoning effort, reuses compatible cached answers and recovers from provider failures. Customers connect their own provider accounts, manage gateway API keys and monitor usage through a dedicated dashboard.

[![Backend CI](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/workflows/ci.yml/badge.svg)](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/workflows/ci.yml)
[![Dashboard CI](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/workflows/dashboard.yml/badge.svg)](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/workflows/dashboard.yml)
[![Quickstart](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/workflows/quickstart.yml/badge.svg)](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/workflows/quickstart.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.12-3776AB)
![FastAPI](https://img.shields.io/badge/FastAPI-009688)
![Next.js](https://img.shields.io/badge/Next.js-000000)
![Redis](https://img.shields.io/badge/Redis-DC382D)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1)

## Engineering highlights

- **2,389 backend tests passed** (7 skipped) on each of Python 3.11, 3.12 and 3.13; five hosted workflows passed on the recorded development revision.
- **88.84% fewer provider calls** and **9.04 ms median exact-hit latency** in a controlled mock workload with 90% intended repeats.
- **83.33% semantic recall**, up from 16.67%, with zero observed false hits among 320 synthetic negatives using local embeddings and verified equivalence.
- **70 requests/second at 143 ms p95** in a historical 42,000-request mock workload.
- Verified real Groq exact-cache reuse with zero additional provider attempts, accounted tokens or accounted provider cost.
- Scoped, encrypted BYOK credentials, tenant-aware quotas, adaptive routing and bounded provider recovery.

See [engineering results](#engineering-results-and-benchmarks) for evidence and measurement boundaries.

## Dashboard preview

![Customer overview, mock-backed demonstration](docs/images/customer-overview.png)

![Exact cache hit, with zero provider attempts in mock demo](docs/images/customer-exact-hit.png)

![Administrator overview, synthetic demonstration](docs/images/dashboard-overview.png)

[Explore the dashboard gallery](docs/dashboard-gallery.md).

## The problem

Integrating several LLM providers means duplicating authentication, model selection, failure handling, usage tracking and cost controls. Sending every prompt to a powerful model also wastes opportunities to reuse results or select a smaller suitable model.

## The solution

A single gateway centralizes those concerns. Workspace policies define which providers and models may execute. The gateway evaluates request complexity and health, applies admission controls, checks compatible cached results, and executes eligible upstream requests with bounded recovery. Accounting and diagnostics make the decisions visible.

## Core features

| Capability | Implementation |
| --- | --- |
| Self-service workspaces | Registration, email verification, sign-in, tenant isolation, customer and administrator consoles |
| Provider access | Encrypted BYOK credentials, OpenAI, Gemini and Groq adapters, customer-issued gateway keys |
| Unified API | Chat completions, SSE streaming, model discovery and OpenAI SDK compatibility |
| Adaptive routing | Small, medium and powerful tiers, automatic reasoning, health-aware selection, customer preferences |
| Resilience | Deadlines, retries, eligible fallbacks, circuit breakers and quality-checked escalation |
| Caching | Redis exact cache, local embeddings, pgvector, shadow evaluation and experimental semantic serving |
| Safety | MatchGuard, verified arithmetic and definition equivalence, generation invalidation |
| Controls | Rate and concurrency limits, budget admission, settlement, usage and estimated savings |
| Developer tools | Playground single-request and conversation modes, SDK examples, structured logs, Prometheus and Grafana |

## System architecture

```mermaid
flowchart LR
  App[External applications] --> API[FastAPI gateway]
  Browser[Customer and administrator browsers] --> BFF[Next.js dashboard]
  BFF --> API
  API --> Auth[Authentication and tenant policy]
  Auth --> Admission[Admission and budget enforcement]
  Auth --> Route[Routing and cache orchestration]
  Admission --> Route
  Route --> Execute[Provider execution]
  Execute --> Groq[Groq]
  Execute --> Gemini[Gemini]
  Execute --> OpenAI[OpenAI]
  Admission <--> Limits[(Redis admission)]
  Route <--> Exact[(Redis exact cache)]
  Route --> Embed[Local CPU embeddings]
  Embed --> DB[(PostgreSQL and pgvector)]
  Auth <--> DB
  Execute --> DB
  API --> Logs[Structured logs]
  API --> Metrics[Prometheus metrics]
  Metrics --> Grafana[Grafana]
```

[Architecture and design decisions](docs/architecture.md).

## Request execution flow

```mermaid
flowchart TD
  Request[Chat request] --> Auth[Authenticate and resolve tenant policy]
  Auth --> Select[Resolve eligible model or auto route and reasoning]
  Select --> Admit[Admit rate, concurrency and budget]
  Admit --> Exact{Compatible exact hit?}
  Exact -->|Yes| Hit[Cached response]
  Exact -->|No| Semantic{Eligible semantic lookup?}
  Semantic -->|Verified serving hit| Hit
  Semantic -->|Miss, shadow or disabled| Execute[Execute provider attempt]
  Execute --> Failure{Recoverable failure before response commitment?}
  Failure -->|Yes| Retry[Bounded retry or eligible fallback]
  Retry --> Execute
  Failure -->|Exhausted| Error[Sanitized error]
  Failure -->|Success| Stream{Streaming?}
  Stream -->|Yes| SSE[Forward SSE and finalize stream]
  Stream -->|No| Quality[Eligible quality check and bounded cascade]
  Quality --> Store[Store eligible complete response]
  SSE --> Store
  Store --> Account[Settle and record usage]
  Hit --> Account
  Error --> Account
  Account --> Finish[Finalize JSON response or stream accounting]
```

Model and reasoning resolution precede cache lookup because they participate in cache identity. Streaming recovery is possible before commitment; a committed stream is governed by idle and total deadlines. Quality cascading is restricted to eligible non-streaming automatic requests.

## Adaptive model routing

| Task | Target tier | Automatic effort | Example real registry alias |
| --- | --- | --- | --- |
| Simple arithmetic and definitions | Small | Low | `groq-gpt-oss-20b` |
| Moderate coding and analysis | Medium | Medium | `gemini-3.8-flash` |
| Complex mathematics and architecture | Powerful | High | `groq-gpt-oss-120b` |

The adaptive BYOK rules consider enabled models, capabilities, context, provider health, recent failures, configured prices, remaining deadline and workspace preferences. A quality policy can raise the minimum tier. The actual tier may differ from the target when availability is constrained. Reasoning effort is forwarded only to compatible models; explicit low, medium, high and provider-default options remain available. The [registry](examples/models.byok-real.yaml) defines aliases, upstream IDs, tiers and estimated prices.

Read the [routing guide](docs/phase15-routing.md) for policy, diagnostics and recovery. Account discovery and historical real inference cover selected providers and models.

## Exact and semantic caching

- **Exact** (new workspace default) reuses eligible complete responses with matching request identity.
- **Semantic shadow** checks compatible candidates and reports potential hits while executing the provider on an exact miss.
- **Experimental semantic serving** can return verified compatible candidates. Customers can opt in when platform capability is enabled.

The real configuration uses offline CPU `sentence-transformers/all-MiniLM-L6-v2` (384 dimensions). PostgreSQL/pgvector retrieves candidates by indexed equivalence signature and cosine similarity. MatchGuard and narrow independent verifiers enforce additional constraints.

For example, `2+3`, `What is 2+3?` and `Calculate 2 + 3` can share a compatible cached answer of `5` after arithmetic normalization and verification. `2+4` requires its own answer, even if its embedding is very similar. Operand order and operators are preserved.

Tenant, model, context, request parameters, effective reasoning, credential revisions, TTL and generation identities constrain reuse. Semantic serving remains experimental. See [caching](docs/byok-cache.md) and [verified equivalence](docs/phase14-1-semantic.md).

## Provider fallback and quality cascading

The gateway uses sequential bounded recovery across enabled, compatible deployments. Health is tracked per connection revision; circuit breakers cool down and permit bounded recovery probes. With a healthy fallback available, BYOK pre-stream first-chunk limits can be reduced to 5, 8 or 12 seconds by complexity and remaining deadline. Eligible non-streaming automatic requests can escalate after deterministic quality checks. The optional LLM judge is disabled for BYOK.

## Quickstart

Install Git and Docker Desktop with Linux containers and Docker Compose v2. Use PowerShell on Windows. Docker supplies Python and Node for the application.

```powershell
git clone https://github.com/AYUSHKUMAR9026/LLM-Gateway.git
cd LLM-Gateway
.\scripts\start-real.ps1
```

Mock-backed demo without billable inference:

```powershell
.\scripts\start-demo.ps1
```

Rebuild after pulling changes:

```powershell
.\scripts\start-real.ps1 -UpdateApi -UpdateDashboard
```

| Service | Local URL |
| --- | --- |
| Public website | http://localhost:3101/welcome |
| Customer dashboard | http://localhost:3101/dashboard |
| Administrator sign-in | http://localhost:3101/login |
| AI Playground | http://localhost:3101/dashboard/playground |
| API base URL | http://localhost:8001/v1 |
| API documentation | http://localhost:8001/docs |

Create an administrator interactively after startup:

```powershell
docker exec -it gateway-byok-demo-api-1 python -m app.cli create-admin --username administrator
```

Stop the local stack with `docker compose -p gateway-byok-demo stop` from the repository root. Both modes share existing volumes and recover the encryption keyring under `%LOCALAPPDATA%\LLM-Gateway`. Keep the keyring private and backed up. Startup applies migrations and refuses to generate a replacement key for an existing customer database. See the [local deployment guide](docs/byok-real.md) and [production deployment](docs/production-deployment.md).

## Customer onboarding

1. Create a workspace from the public website, verify email and sign in.
2. Connect your provider API keys and test model discovery.
3. Enable compatible models in Models & optimization and select routing and caching preferences.
4. Generate a gateway API key and copy its one-time value.
5. Try the Playground or connect an external application.
6. Monitor requests, tokens, costs and estimated savings.

A provider key authorizes the gateway against your provider account. A gateway key authorizes your application against your workspace. Ordinary onboarding and experimental semantic opt-in require no individual administrator approval when their platform capabilities are enabled. See [onboarding](docs/self-service-onboarding.md) for local email verification.

## External application integration

Install the Python SDK with `python -m pip install openai`. Set `GATEWAY_API_KEY` privately in your environment; select an explicit enabled alias or enable automatic routing for `auto`.

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:8001/v1",
    api_key=os.environ["GATEWAY_API_KEY"],
)
response = client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "What is 2 + 3?"}],
)
print(response.choices[0].message.content)
```

[Python, JavaScript, curl, PowerShell and streaming integration](docs/api-integration.md).

## Engineering results and benchmarks

| Evidence type | Recorded result |
| --- | --- |
| Hosted regression tests | 2,389 passed and 7 skipped on each Python version on [development revision bf7cc5d](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/52103981845) |
| Synthetic semantic evaluation | 80/96 equivalent pairs accepted versus 16/96 previously; 0/320 negative pairs accepted, [evaluation](docs/phase14-1-semantic.md) |
| Controlled mock exact-cache workload | 88.84% fewer provider generation calls and 9.04 ms median cache-hit latency at 90% intended repeats, [report](backend/eval/reports/performance/qualification.md) |
| Mock throughput | 42,000 requests at 70 rps, 143 ms p95, 41,999 successful responses, [report](backend/eval/reports/performance/qualification.md) |
| Real Groq provider | Exact hit with zero additional attempts, accounted tokens and costs, [runtime evidence](docs/byok-cache.md) |
| Configured recovery limit | Easy-task first-chunk ceiling of approximately 5 seconds with healthy fallback versus previous 45-second limit, [routing evidence](docs/phase15-routing.md) |
| Synthetic analytics | One million request records across 50 tenants, [qualification](backend/eval/reports/dashboard/qualification.md) |

Historical benchmark results describe their specific workloads. Provider costs are estimates calculated from configured rates and observed usage. See [evidence index](docs/evidence-index.md) for methodology and limitations.

## Technology stack

Python 3.12, FastAPI, Pydantic, async SQLAlchemy, Alembic, PostgreSQL with pgvector, Redis, Sentence Transformers, Next.js, React, TypeScript, Tailwind CSS, Docker Compose, Prometheus, Grafana, pytest, Playwright and GitHub Actions.

## Repository structure

| Directory | Contents |
| --- | --- |
| [backend/](backend/) | API, adapters, domain services, migrations, tests and evaluation |
| [dashboard/](dashboard/) | Customer portal, administrator console and browser tests |
| [examples/](examples/) | SDK integration and model registries |
| [scripts/](scripts/) | Startup and smoke checks |
| [observability/](observability/) | Metrics, rules and dashboards |
| [docs/](docs/) | Guides, diagrams, design decisions and evidence index |

## Testing and CI/CD

GitHub Actions covers backend lint and type checks, tests and coverage, dashboard lint/typecheck/build and browser tests, mock quickstart, Markdown links and separate embedding/performance workflows. See [contributing](CONTRIBUTING.md) for isolated test databases and local commands, and [workflow definitions](.github/workflows/).

## Security and tenant isolation

Customer sessions and gateway keys are scoped to authenticated tenants. Provider credentials are encrypted at rest and decrypted for eligible attempts. Keys are masked in management views. Workspace permissions, cache generations, context and credential fingerprints prevent unintended cross-tenant reuse. Production deployments require secure secrets, HTTPS and email configuration. See [security design](docs/security.md), [credential security](docs/provider-credentials-security.md) and [private vulnerability reporting](SECURITY.md).

## Known limitations

- Semantic serving and ML-based routing remain experimental. Wider production safety and real-provider quality qualification are incomplete.
- Deterministic quality checks can miss incorrect outputs. Streaming cannot replay an already committed response.
- Budget thresholds gate admission; an admitted request can overshoot at settlement.
- Provider invoices can differ from accounted costs. Usage queues are best effort and breaker health is process-local.
- Production capacity, long-duration reliability, HA and security certification require further qualification.

[Full limitations](docs/limitations.md).

## Documentation

Start with the [documentation index](docs/README.md) for customer, developer, administrator and operator guides, historical reports and architecture decision records.

## License and author

[MIT License](LICENSE) · [Ayush Kumar](https://github.com/AYUSHKUMAR9026)
