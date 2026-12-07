# LLM Gateway - Phase 2

Async OpenAI-compatible text chat over OpenAI, Groq, Gemini, and a deterministic mock, with
PostgreSQL-backed tenants and API keys, explicit migrations, an admin API/CLI, and asynchronous
request accounting. Provider traffic uses httpx directly; the OpenAI SDK is a dev/example dependency.
Redis is provisioned but unused. No retries, routing policy, rate limits, or response caching exist yet.

## Architecture

```mermaid
flowchart LR
    Client[Application / OpenAI SDK] --> API[FastAPI + body limit + request IDs]
    API --> Auth[Tenant-key authentication]
    Auth --> Gateway[Gateway service + accounting]
    YAML[Validated model registry] --> Gateway
    Gateway --> Providers[OpenAI / Groq / Gemini / Mock]
    Providers --> Pool[Shared async httpx pool]
    Gateway --> Queue[Bounded in-memory usage queue]
    Queue --> Writer[Background batch writer]
    Auth --> Repo[Repositories]
    Writer --> Repo
    Admin[Admin API / CLI] --> Repo
    Repo --> DB[(PostgreSQL + pgvector)]
```

SQLAlchemy async engine/session factory and the shared HTTP client are created in the app lifespan.
The writer drains before the DB engine is disposed. Sessions are never shared across concurrent
requests. Services orchestrate repositories; SQL statements live in the repository/database layers.

## Start from a clean clone

Prerequisites: Docker with Compose 2.24+, Python 3.11+, and uv. GNU Make is optional. No paid-provider
keys are needed. Configure `.env` from `.env.example` if desired; all defaults are development values.

```bash
docker compose up --build --detach --wait
docker compose exec -T api alembic upgrade head
seed=$(docker compose exec -T api python -m app.cli seed)
export GATEWAY_TENANT_KEY=$(printf '%s' "$seed" | python -c 'import json,sys; print(json.load(sys.stdin)["key"])')
uv sync --directory backend --frozen --python 3.12
uv run --directory backend python ../examples/openai_client_demo.py
```

PowerShell:

```powershell
docker compose up --build --detach --wait
docker compose exec -T api alembic upgrade head
$seed = docker compose exec -T api python -m app.cli seed | ConvertFrom-Json
$env:GATEWAY_TENANT_KEY = $seed.key
uv sync --directory backend --frozen --python 3.12
uv run --directory backend python ../examples/openai_client_demo.py
```

The API listens on `127.0.0.1:8000` with reload in Compose. PostgreSQL is bound only to
`127.0.0.1:55432`; Redis has no published port. Both use named volumes. `docker compose down`
stops the stack without deleting data. `seed` ensures a single `demo` tenant and creates a **new** key
on each run. It prints a one-time warning on stderr and JSON on stdout. Store the key securely;
there is no endpoint to recover it. Old seed keys remain valid until revoked or expired.

Migrations never run automatically, in dev or production. Run the explicit command above before
seeding or using the API. The initial migration installs `vector` and creates the tables/indexes;
embeddings and vector operations are not implemented. Migration privileges must permit extension
creation. The API image runs as a non-root OS user; database privileges are independently configured.

For local execution, start PostgreSQL, migrate with `uv run --directory backend alembic upgrade head`,
then run `uv run --directory backend uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --no-access-log`.
Those commands work in bash and PowerShell. Do not bind the local and Docker APIs to the same port.
Local settings read the repository-root `.env`; process environment takes precedence. Compose
injects its internal DB URL and mounted model path. Use its `POSTGRES_*` variables for connection
overrides; passwords with URL-reserved characters require a properly URL-encoded connection URL.

### Make targets and PowerShell equivalents

| Make | Direct command (also works in PowerShell) |
| --- | --- |
| `make up` | `docker compose up --build --detach --wait` |
| `make down` | `docker compose down` |
| `make migrate` | `docker compose exec -T api alembic upgrade head` |
| `make seed` | `docker compose exec -T api python -m app.cli seed` |
| `make test` | `uv run --directory backend --frozen pytest` |
| `make typecheck` | `uv run --directory backend --frozen mypy app tests scripts ../examples` |
| `make benchmark` | `docker compose --profile test run --rm --entrypoint /app/.venv/bin/python tests -m scripts.benchmark` |

`make lint` runs both commands below; `make format` uses the following formatting/fix commands.
All are PowerShell-compatible:

```sh
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
# Formatting:
uv run --directory backend --frozen ruff format . ../examples
uv run --directory backend --frozen ruff check --fix . ../examples
```

`make run-local` expands to the Uvicorn command above. `make test-docker` runs the two test-profile
commands in the verification section below. The runtime Docker stage excludes dev dependencies.

## Schema

```mermaid
erDiagram
    tenants ||--o{ api_keys : owns
    tenants ||--o{ request_logs : generates
    api_keys ||--o{ request_logs : authenticates
    tenants {
        uuid id PK
        string name
        string slug UK
        string status
        text_array allowed_models "null = all enabled; empty = none"
        timestamptz created_at
        timestamptz updated_at
    }
    api_keys {
        uuid id PK
        uuid tenant_id FK
        string name
        string key_prefix UK
        string key_hash "HMAC only"
        string status
        timestamptz created_at
        timestamptz last_used_at
        timestamptz revoked_at
        timestamptz expires_at
    }
    request_logs {
        uuid id PK
        uuid tenant_id FK
        uuid api_key_id FK
        text requested_model
        text resolved_model
        text provider
        text upstream_model
        string status
        text error_type
        int http_status
        bigint prompt_tokens
        bigint completion_tokens
        bigint total_tokens
        boolean usage_estimated
        numeric input_price_per_million
        numeric output_price_per_million
        numeric cost "18,8"
        numeric latency_ms
        numeric time_to_first_token_ms
        boolean stream
        text cache_status "reserved, always null"
        timestamptz created_at
        jsonb request_body "opt-in only"
        jsonb response_body "opt-in only"
    }
```

Tenant/key/log statuses have DB check constraints. Foreign keys preserve attribution; there are no
delete endpoints. Key prefixes have a unique index. Request logs have indexes on
`(tenant_id, created_at)`, `(tenant_id, resolved_model, created_at)`, and `(api_key_id, created_at)`.
Unknown models leave resolved/provider/upstream fields null. Prices use `Numeric(24,12)`, costs
`Numeric(18,8)`, and timings `Numeric(18,3)`. All timestamps are timezone-aware; sessions use UTC.

For future monthly partitioning, migrate to `PARTITION BY RANGE(created_at)` with UTC monthly
boundaries and a composite `(id, created_at)` primary key (PostgreSQL requires the partition key in
partitioned uniqueness constraints). Backfill and validate existing rows before swapping tables;
create future partitions and retention maintenance explicitly. The server-generated UUID remains
the request identity. Partitioning and retention jobs are **not** implemented in this phase.

## Authentication and tenant isolation

Keys use `lgw_<8-character-prefix>_<43-character-random-secret>`. Python `secrets` generates both
components. Only HMAC-SHA256 hashes are stored, using `KEY_HASH_SECRET`; hashes are verified with
`hmac.compare_digest`. A prefix lookup returns a bounded cached snapshot for `AUTH_CACHE_TTL`
seconds (default 10; 0 disables caching). Raw keys are never cached or persisted. Digests are checked
on every request; expiry is checked against the current time even on cache hits. Losing or rotating
the hashing secret invalidates existing keys: create replacement keys through a controlled rotation.

Missing, malformed, unknown, revoked, expired, and wrong-secret keys share a generic 401 response.
A valid key for a suspended tenant receives 403. Admin operations require a separate Bearer
`ADMIN_TOKEN`, compared in constant time. Authentication DB failures return 503, not an authorization
bypass. Revocation, suspension, and allow-list edits can take up to the configured cache TTL to reach
each worker; there is no Redis invalidation or cross-process cache coordination yet.

`authenticate(request)` returns a frozen `AuthContext` containing tenant UUID, slug, key UUID,
and model permissions. `last_used_at` updates are queued rather than awaited on the request path.
An in-process throttle and a conditional DB update limit writes to roughly once per minute per key,
including across workers. These timestamps are best-effort, not audit guarantees.

`allowed_models=null` permits all enabled registry entries; `[]` permits none. Lists contain unique
gateway aliases, validated by the admin service. `/v1/models` filters by these permissions, including
only enabled entries. Requests using `provider/upstream_model` or a mock failure suffix resolve to the
same canonical alias before checking permissions. Denied models return 403; unknown/disabled models
return 404. Models whose provider lacks a key remain discoverable but return 503 when requested.

## Completion API

```bash
curl http://localhost:8000/v1/models -H "Authorization: Bearer $GATEWAY_TENANT_KEY"
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_TENANT_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"mock-echo","messages":[{"role":"user","content":"Hello"}],"max_tokens":100}'
curl -N http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_TENANT_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"mock/echo","messages":[{"role":"user","content":"Hello"}],"stream":true}'
```

PowerShell:

```powershell
$headers = @{ Authorization = "Bearer $env:GATEWAY_TENANT_KEY" }
Invoke-RestMethod http://localhost:8000/v1/models -Headers $headers
$body = @{model='mock-echo'; messages=@(@{role='user';content='Hello'})} | ConvertTo-Json -Depth 5
Invoke-RestMethod http://localhost:8000/v1/chat/completions -Method Post -Headers $headers -ContentType application/json -Body $body
# The SDK demo exercises streaming without PowerShell curl quoting differences:
uv run --directory backend python ../examples/openai_client_demo.py
```

Supported fields remain `model`, text `messages`, `temperature`, `max_tokens`, `top_p`, `stop`, and
`stream`. Extra fields are accepted and ignored. No tools, multimodal messages, multiple choices,
or structured output modes are implemented. Successful SSE streams end with `data: [DONE]`.
Before the first chunk, failures retain their HTTP status; after headers, failures are SSE OpenAI
error events followed by `[DONE]` with HTTP 200. Clients must check for error events.

All errors use `{"error":{"message":"...","type":"...","param":null,"code":"..."}}`, including
validation (400), unknown resources (404), conflicts (409), and body limits (413). Provider timeout
maps to 504, rate limit to 429, network/unavailable to 503, bad requests to 400, upstream auth to 502,
and malformed responses to 502. Unexpected exceptions return generic 500 responses with no details.
Retryability remains exception metadata; no retries or fallback occur.

`X-Request-ID` compatibility is preserved: valid caller strings are echoed, otherwise generated.
Every HTTP request also gets a fresh server UUID in `X-Gateway-Request-ID`, reused as
`request_logs.id`. Caller IDs cannot create duplicate log primary keys or collide across tenants.
`/healthz` checks liveness. `/readyz` separately reports real DB connectivity and provider key
configuration; it does not validate migrations, upstream reachability, or provider credentials.
`MAX_BODY_BYTES` limits declared and chunked bodies before parsing or provider dispatch.

## Admin API and CLI

Admin list endpoints use `offset` (default 0) and `limit` (default 50, maximum 100), returning
`{data,total,offset,limit}`. Tenant/key responses use explicit schemas; listings and revocations
never include raw keys or hashes. Only key creation returns `key`, once.

| Method | Path | Purpose |
| --- | --- | --- |
| POST / GET | `/admin/tenants` | Create / list tenants |
| GET / PATCH | `/admin/tenants/{id}` | Inspect / change name, status, allowed_models |
| POST / GET | `/admin/tenants/{id}/keys` | Create / list keys |
| POST | `/admin/keys/{id}/revoke` | Revoke, idempotently |
| GET | `/admin/usage` | Paginated aggregates |

```bash
export ADMIN_TOKEN=dev-admin-token  # Development only
curl http://localhost:8000/admin/tenants -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' -d '{"name":"Team A","slug":"team-a","allowed_models":["mock-echo"]}'
# Replace UUIDs with values from creation/list responses:
curl http://localhost:8000/admin/tenants/TENANT_UUID/keys -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' -d '{"name":"backend","expires_at":"2030-01-01T00:00:00Z"}'
curl -X PATCH http://localhost:8000/admin/tenants/TENANT_UUID -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'Content-Type: application/json' -d '{"status":"suspended"}'
curl -X POST http://localhost:8000/admin/keys/KEY_UUID/revoke -H "Authorization: Bearer $ADMIN_TOKEN"
curl 'http://localhost:8000/admin/usage?group_by=model&provider=mock&limit=20' -H "Authorization: Bearer $ADMIN_TOKEN"
```

PowerShell:

```powershell
$adminHeaders = @{Authorization='Bearer dev-admin-token'} # Development only
$tenant = Invoke-RestMethod http://localhost:8000/admin/tenants -Method Post -Headers $adminHeaders -ContentType application/json -Body '{"name":"Team A","slug":"team-a","allowed_models":["mock-echo"]}'
$key = Invoke-RestMethod "http://localhost:8000/admin/tenants/$($tenant.id)/keys" -Method Post -Headers $adminHeaders -ContentType application/json -Body '{"name":"backend"}'
Invoke-RestMethod "http://localhost:8000/admin/tenants/$($tenant.id)" -Method Patch -Headers $adminHeaders -ContentType application/json -Body '{"status":"suspended"}'
Invoke-RestMethod "http://localhost:8000/admin/keys/$($key.id)/revoke" -Method Post -Headers $adminHeaders
Invoke-RestMethod 'http://localhost:8000/admin/usage?group_by=model&provider=mock&limit=20' -Headers $adminHeaders
```

`/admin/usage` supports `tenant_id`, canonical `model`, `provider`, `from` (inclusive), `to`
(exclusive), and `group_by=day|model|provider|tenant`. Dates require a timezone; day buckets use UTC.
Responses contain requests, success/error counts, prompt/completion/total tokens, total Decimal cost
(JSON string), average latency, and continuous p95 latency. Unknown-model failures form null model/
provider groups when unfiltered. Percentiles describe recorded request latency, including failures.

CLI commands work in bash and PowerShell (or through `docker compose exec -T api python -m app.cli`):

```sh
uv run --directory backend python -m app.cli create-tenant --name 'Team B' --slug team-b
uv run --directory backend python -m app.cli create-key --tenant-id TENANT_UUID --name backend
uv run --directory backend python -m app.cli seed
```

## Request accounting, costs, and privacy

Every authenticated completion reaching `Gateway.complete` or `Gateway.stream` submits exactly one
log record, including resolution failures, denied models, provider errors, unexpected errors, and
client disconnects. Auth failures, parsing failures, health, admin, and model-list requests do not
reach those service methods and are not request-log rows. For streaming errors, `http_status` is
the actual downstream status (200 after headers); `status=error` and `error_type` retain the failure.
Disconnects use `error_type=client_disconnected`, including before the first upstream chunk.

Registry prices are parsed directly as Decimal and snapshotted before dispatch. The pure cost
function computes `(prompt_tokens * input_price + completion_tokens * output_price) / 1_000_000`
and rounds half up to eight decimal places. Money never uses binary float arithmetic. Sample prices
are illustrative: verify them before using paid providers. DB rows retain snapshots even after a
registry change. This is accounting data, not a guarantee of provider billing equivalence.

Provider-reported usage is preferred. A stream without usage estimates completion tokens as
`ceil(UTF-8 output bytes / 4)`, and prompt tokens as the sum of per-message byte estimates plus four
tokens per message and two for framing. This deliberately cheap approximation varies by language,
provider, and model. Such rows set `usage_estimated=true`. Errors before any output with no reported
usage record zero tokens/cost as **unknown estimated usage**, not proof of no upstream charge.
Partial streams retain known cumulative usage or estimate output generated so far. TTFT measures
the first nonempty content delta; role-only chunks do not count. Total latency excludes queue flush.

`UsageLogger` submits with `put_nowait` to a bounded queue. A background worker batches records and
throttled key touches into transactions. Full queues drop records, increment `dropped_records`, and
emit a warning. DB write failures increment `failed_records`; they do not affect the completion.
Shutdown drains up to `USAGE_SHUTDOWN_TIMEOUT` then drops remaining work. The queue is in memory:
process crashes, shutdown deadlines, overload, and DB failures can lose logs. Durable delivery and
metrics are later work. No provider retries are hidden in this writer.

Bodies default to SQL NULL. Only `LOG_REQUEST_BODIES=true` stores parsed supported request fields
and normalized responses (stream chunks under `response_body.chunks`). No headers, tenant keys,
hashes, or provider secrets are attached. Body logging can retain confidential prompts, personal
data, and secrets users put in message text; it also increases memory/disk use and has no automatic
retention policy. Enable only with a suitable data policy. Structured JSON operational logs use a
safe field list and redact configured secrets; they never include bodies or raw exception messages.

## Configuration and production

Every variable and default is in `.env.example`: provider keys/URLs/timeouts, HTTP pool limits,
database URL/schema/pool/timeouts, auth TTL/capacity/throttling, body size, logging queue/batch/flush/
shutdown settings, and `LOG_REQUEST_BODIES`. `USAGE_LOGGING_ENABLED=false` is an explicit diagnostic
switch for the acceptance benchmark; it disables accounting, not authentication or last-used updates.

`APP_ENV=production` (and `test`) rejects missing, short (<32-character), or known development
`ADMIN_TOKEN` / `KEY_HASH_SECRET` values. Generate independent secrets, for example using
`python -c "import secrets; print(secrets.token_urlsafe(32))"` twice, then configure them through your
deployment environment. Validation hides input values in error messages. Production never runs
migrations automatically. The supplied Compose setup is for development with reload; use the image's
default command for production and explicitly configure DB credentials and deployment networking.

## Model registry and providers

`backend/models.yaml` is loaded and validated on startup. Missing/invalid files, duplicate aliases or
qualified IDs, bad metadata, and empty registries fail startup. Both aliases and registered
`provider/upstream_model` names work. Disabled models cannot be resolved. Restart after YAML edits.

```yaml
models:
  - name: mock-echo
    provider: mock            # openai | groq | gemini | mock
    upstream_model: echo
    input_price_per_1m: 0     # Decimal USD metadata
    output_price_per_1m: 0
    tier: small               # small | medium | powerful; unused for selection
    context_window: 8192
    enabled: true
```

```python
class LLMProvider(ABC):
    async def complete(self, request: ProviderRequest) -> NormalizedResponse: ...
    def stream(self, request: ProviderRequest) -> AsyncGenerator[NormalizedChunk, None]: ...
```

Real adapters use [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions),
[Groq compatibility](https://console.groq.com/docs/openai), and
[Gemini compatibility](https://ai.google.dev/gemini-api/docs/openai). They share HTTP/SSE transport;
Groq usage extensions normalize centrally, and Gemini maps developer messages to system messages.
Usage and finish reasons are validated. Missing full-response usage is a protocol error; missing
stream usage is estimated for accounting. Upstream responses are closed on cancellation, including
idle streams under ASGI 2.0/2.4. Each real provider is enabled only with a configured API key.

Add an adapter by implementing the interface, normalizing errors, adding typed settings and registry
provider support, and registering it only when configured. Add respx success/error/stream/cleanup
tests. Adapters need no knowledge of persistence or tenant policy. Change only `model` to select
`mock/echo`, `openai/gpt-4o-mini`, `groq/llama-3.3-70b-versatile`, or `gemini/gemini-2.5-flash`, subject
to permissions and account availability. For the SDK demo set `GATEWAY_MODEL`.

Mock replies are deterministic, with fake whitespace token counts and configurable latency. Use
`X-Mock-Failure` or a suffix like `mock/echo:timeout` for `timeout`, `rate_limit`, `unavailable`,
`bad_request`, `auth_error`, or `malformed_stream`. Failure headers do not affect real providers.

## Verification and benchmark

Integration tests use the **real Compose PostgreSQL server**, a separate `gateway_test` database,
and a fresh UUID-named schema per test, dropped afterward. Tests do not silently skip when the DB is
unavailable. Prepare once (bash and PowerShell):

```sh
docker compose up --detach --wait postgres
docker compose exec -T postgres createdb -U gateway gateway_test
uv run --directory backend --frozen pytest
```

If `gateway_test` already exists, omit `createdb`. `TEST_DATABASE_URL` overrides the local test URL.
The role needs permission to create schemas in this test database. No test uses the application DB.
Windows tests use a selector event loop for asyncpg. CI tests Python 3.11/3.12/3.13 against pgvector
PostgreSQL and separately builds/migrates/seeds the runtime stack and exercises the official SDK.

The Linux Docker test profile is also reproducible from either shell:

```sh
docker compose --profile test build tests
docker compose --profile test run --rm tests
docker compose --profile test run --rm --entrypoint /app/.venv/bin/python tests -m scripts.benchmark
```

Coverage measures the entire app at a 90% minimum, including greenlet/thread switches used by
SQLAlchemy. Tests cover auth, tenant isolation, admin CRUD/pagination/aggregates, Decimal costs,
estimated usage, body privacy, full queues, failed writers, shutdown, disconnects, and exactly-once
record submission for 200 requests with 20 concurrent. Real paid-provider smoke tests still require
your credentials. The benchmark performs five alternating pairs of 200 mock requests at concurrency
20, with warm auth, real PostgreSQL, real loopback HTTP through Uvicorn, and coverage disabled.
Operational request logs are suppressed equally in both modes to isolate accounting. It reports all
trials, median mean/p50/p95 latency, throughput, persisted row counts, and a paired 95% Student-t
interval for the mean-latency difference. Garbage is collected between trials; GC remains enabled
during timing. Five pairs give a noisy estimate, not an equivalence guarantee. This isolates accounting
overhead in a local HTTP deployment; it is not a paid-provider or internet-network performance claim. Results from this implementation
are recorded in `backend/benchmark-results.json` after verification.

Measured on this local Docker setup (five pairs, 200 requests per trial, 20 concurrent, zero mock
latency; values below are medians across trials):

| Measurement | Logging disabled | Logging enabled |
| --- | --- | --- |
| HTTP mean request latency | 61.364 ms | 58.422 ms |
| HTTP p50 | 55.292 ms | 50.359 ms |
| HTTP p95 | 115.079 ms | 115.644 ms |
| HTTP throughput | 300.360 req/s | 318.132 req/s |

The paired mean-latency difference was -0.950 ms, with a 95% t interval of [-9.429, 7.529] ms:
this HTTP sample does not distinguish an increase. All 1,005 enabled records (1,000 measured plus
five warm-ups) persisted; no records failed or dropped. A separate, more sensitive in-process ASGI
diagnostic measured 4.986 ms disabled versus 5.975 ms enabled, with a paired difference of +0.937 ms
and interval [0.034, 1.840] ms. Thus strict zero overhead is **not** established; accounting has a
detectable cost when network/server overhead is removed. Both sets of individual trials are retained
in the results file. Treat these as local acceptance measurements, not production capacity promises.

## 12-phase roadmap

1. Foundation and unified gateway - complete.
2. Multi-tenancy, API keys, request logging and cost tracking - implemented here.
3. Retries and fallback.
4. Load balancing and circuit breaker.
5. Rate limiting and budgets.
6. Exact and semantic caching.
7. Cache safety and invalidation.
8. Model routing.
9. Evaluation and quality-checked cascading.
10. Observability.
11. Admin dashboard.
12. Benchmarking and hardening.

## Deferred to later phases

Provider retries/fallback; load balancing and circuit breakers; rate limits/budgets; response caches,
embeddings, cache invalidation; model routing policy; evaluations/cascades; metrics/tracing and
Prometheus/Grafana; dashboard; broad benchmarking/production hardening; monthly log partitioning,
retention automation, and durable logging. Redis is unused. The small auth lookup cache and narrow
logging benchmark are explicit Phase 2 requirements, not implementations of later roadmap phases.
