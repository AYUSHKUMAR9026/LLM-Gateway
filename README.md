# LLM Gateway - Phase 5

Async OpenAI-compatible text chat over OpenAI, Groq, Gemini, and a deterministic mock, with
PostgreSQL-backed tenants and API keys, explicit migrations, an admin API/CLI, and asynchronous
request accounting. Provider traffic uses httpx directly; the OpenAI SDK is a dev/example dependency.
Redis enforces rate limits and tracks monthly budget reservations. A dedicated executor provides bounded retries, deadlines, and
deployment balancing, passive health tracking and circuit breakers. Routing policy and response caching remain deferred.

## Architecture

```mermaid
flowchart LR
    Client[Application / OpenAI SDK] --> API[FastAPI + body limit + request IDs]
    API --> Auth[Tenant-key authentication]
    Auth --> Gateway[Gateway service + accounting]
    YAML[Validated model registry] --> Gateway
    Gateway --> Selector[BalancedSelector: deployments then fallback models]
    Selector --> Executor[Executor: deadline + retry policy]
    Executor --> Providers[OpenAI / Groq / Gemini / Mock]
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
`127.0.0.1:55432`; Redis binds only to `127.0.0.1:56379`. Both use named volumes. `docker compose down`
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
    request_logs ||--o{ request_attempts : records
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
    request_attempts {
        uuid id PK
        uuid request_log_id FK
        int attempt_number
        text provider
        text upstream_model
        text deployment_id "nullable; Phase 4"
        string status
        text error_type
        int http_status
        numeric latency_ms
        numeric backoff_ms_before
        timestamptz created_at
    }
    request_logs {
        uuid id PK
        uuid tenant_id FK
        uuid api_key_id FK
        int attempts
        boolean fallback_used
        text requested_model
        text resolved_model
        text provider
        text upstream_model
        text deployment_id "nullable; Phase 4"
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
create future partitions and retention maintenance explicitly. The request UUID remains
the request identity. Partitioning and retention jobs are **not** implemented in this phase.

## Retry and fallback execution

Gateway owns authorization, model resolution and accounting. `CandidateSelector.select(request,
primary)` supplies ordered candidates; `StaticFallbackSelector` expands registry edges depth first,
preserving declaration order and deduplicating targets. Phase 4 uses `BalancedSelector` and an asynchronous `HealthStateStore` interface.
The static selector remains available for legacy/custom execution policies. `Executor.execute` yields normalized responses/chunks and fills the supplied
per-request `ExecutionReport`: attempts, skipped candidates with reasons, final target, fallback flag,
and elapsed seconds. Clock, async sleep, uniform random source and timeout runner are injectable.

```mermaid
flowchart TD
    A[Resolve primary and check tenant permission] --> B[Select primary then static fallbacks]
    B --> C{Allowed, configured, enabled and context fits?}
    C -- No: note skip --> N{Next candidate?}
    C -- Yes --> D{Deadline budget and total attempt cap permit?}
    D -- No --> E[504 deadline or terminal upstream error]
    D -- Yes --> F[Call upstream / await first chunk]
    F -- Success --> G[Commit headers; deliver response or stream]
    F -- Bad request --> H[400 immediately]
    F -- Provider auth error --> N
    F -- Retryable error --> I{Retry budget and delay fit?}
    I -- Yes --> J[Full jitter backoff; respect Retry-After]
    J --> D
    I -- No --> N
    N -- Yes --> C
    N -- No --> K[503 with Retry-After when all routes are blocked]
    G -- Stream failure or timeout --> L[SSE error then DONE; no restart]
    G -- Success --> M[Log successful usage and all attempts]
```

Attempts include the initial call. Retry delays use full jitter from zero to
`min(RETRY_MAX_DELAY_MS, RETRY_BASE_DELAY_MS * 2^retry_index)`, starting at index zero.
For HTTP 429/503, numeric and HTTP-date Retry-After values are parsed; valid values impose a minimum
wait, capped by `RETRY_AFTER_MAX_SECONDS`. If the original upstream wait cannot fit the remaining
deadline plus the minimum useful attempt budget, execution skips retries on that target immediately.
A client disconnect cancels the upstream call or backoff before any new attempt starts.
Provider credential failures log the provider name at ERROR, never the key, and immediately try the
next allowed target. Malformed provider responses count as deployment failures and may use another
deployment; ordinary bad requests remain terminal.

The hard request deadline starts at HTTP ingress and covers body reads, authentication, all targets,
backoff, and stream lifetime. Authentication and body-read timeouts happen before accounting;
authenticated requests reaching the gateway always produce their best-effort log. Each upstream await is
bounded by the remaining budget. `REQUEST_MIN_ATTEMPT_SECONDS` reserves a configurable minimum useful
budget before starting an attempt; this is a conservative admission heuristic, not a prediction of
upstream latency. Deadline exhaustion returns `request_deadline_exceeded` (504). Exhausted upstream
timeouts/unavailability return 502 when a circuit has not blocked all routes. All-open or saturated
chains use the Phase 4 last-resort policy and then 503 with a sanitized, capped Retry-After. Messages never include raw upstream response bodies or credentials.

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `RETRY_MAX_ATTEMPTS_PER_TARGET` | 3 | Initial call plus retries, 1?100 |
| `RETRY_BASE_DELAY_MS` | 100 | Initial full-jitter ceiling in milliseconds |
| `RETRY_MAX_DELAY_MS` | 2000 | Exponential jitter ceiling in milliseconds |
| `RETRY_AFTER_MAX_SECONDS` | 30 | Maximum Retry-After wait/header value |
| `REQUEST_DEADLINE_SECONDS` | 60 | Total request deadline from HTTP ingress in seconds |
| `REQUEST_MAX_TOTAL_ATTEMPTS` | 8 | Global attempt cap across the chain |
| `REQUEST_MIN_ATTEMPT_SECONDS` | 0.01 | Minimum remaining budget to admit an attempt |
| `FIRST_CHUNK_TIMEOUT_SECONDS` | 10 | Maximum wait for first upstream chunk |
| `STREAM_IDLE_TIMEOUT_SECONDS` | 30 | Maximum wait between upstream chunks |
| `FALLBACK_MAX_CHAIN_LENGTH` | 4 | Maximum distinct targets including primary |

Model entries may declare ordered canonical aliases:

```yaml
# In a model entry:
fallbacks: [mock-echo]
```

The supplied `mock-primary` uses `upstream_model: echo:unavailable` and falls back to `mock-echo`,
working entirely locally. Change the SDK demo's `GATEWAY_MODEL` to `mock-primary` to exercise it:

```bash
export GATEWAY_MODEL=mock-primary
uv run --directory backend python ../examples/openai_client_demo.py
```

```powershell
$env:GATEWAY_MODEL = 'mock-primary'
uv run --directory backend python ../examples/openai_client_demo.py
```

Startup rejects missing/disabled references, self-reference, cycles, and oversized expanded chains.
A lower capability tier emits a warning. Permission checks apply to canonical aliases: disallowed
fallbacks are skipped silently and recorded in the execution report. Pre-flight context checks use
the existing byte estimator plus explicitly requested output tokens. Candidates too small are skipped;
recognized upstream context-length errors may try only a strictly larger context window. Estimation
is approximate and cannot guarantee provider acceptance. Other bad requests return immediately.
Disabled or unconfigured primaries are skipped without counting a provider attempt.

The response body `model` retains the requested alias, including for chunks, preserving Phase 1/2
client compatibility. `X-Gateway-Provider` and `X-Gateway-Model` identify the actual provider and upstream
model; `X-Gateway-Attempts` counts calls and `X-Gateway-Fallback-Used` is `true`/`false`.
`X-Gateway-Request-ID` correlates the log. Execution error responses include available metadata too.
Streams prime the upstream iterator before constructing the SSE response, so pre-first-chunk errors
can still return proper HTTP statuses or transparently retry/fall back. Even a role-only first chunk
commits the stream: from then on there is no retry or fallback. Failure, total-deadline expiry or an
idle timeout produces an SSE OpenAI-style error followed by `[DONE]`, with HTTP 200 and an error log.
First-chunk timeout is a retryable ProviderTimeout. Disconnects close the upstream iterator immediately.

Migration `0002` adds `request_logs.attempts` (historical rows default to 0), `fallback_used`, and
`request_attempts`. Existing `resolved_model`, `provider`, and `upstream_model` always describe the final
executed target; `requested_model` stays original. Attempts store sequence, provider/upstream model,
status, normalized error type, HTTP status (upstream if known, normalized otherwise), latency and preceding backoff. Their
UUID foreign key to `request_logs.id` prevents orphan trails; parent and trail commit atomically through
the existing best-effort bounded writer. Colliding IDs retain the first parent and trail. The admin
trail endpoint returns an ordered list (empty for unknown IDs or no recorded attempts). Usage aggregates
include fallback_rate (fraction of requests) and avg_attempts, including zero-attempt requests.

Successful attempts contribute actual tokens and Decimal cost to request logs. Failed calls with no
usage contribute zero. Phase 5 charges estimated usage for partially generated failed/cancelled streams;
attempts deliberately have no billing fields. Providers may charge for other failed attempts: those
unknown charges are **not** represented. Accounting is not an
upstream invoice. Skips are available in the execution report, not persisted as provider attempts.

Mock scripts may use `X-Mock-Failure` or a model suffix. Existing failures remain supported, plus
`rate_limit_then_success_2` (also unavailable/timeout), `retry_after_2`, `slow_first_1000` (ms), and
`stall_1_1000` (stall after one emitted chunk for 1000 ms). The header affects only the primary mock
attempts, never real adapters; a fallback can have its own script in its registered upstream model.
An unrecognized colon suffix in a registered mock upstream name remains an ordinary model name.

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
bypass. Admin revocation, suspension, and allow-list edits evict affected snapshots immediately on the
serving instance. Redis pub/sub broadcasts invalidations to other instances; the configured TTL bounds staleness if a broadcast is lost.

`authenticate(request)` returns a frozen `AuthContext` containing tenant UUID, slug, key UUID,
model permissions, limits, and budget settings. `last_used_at` updates are queued rather than awaited on the request path.
An in-process throttle and a conditional DB update limit writes to roughly once per minute per key,
including across workers. These timestamps are best-effort, not audit guarantees.

`allowed_models=null` permits all enabled registry entries; `[]` permits none. Lists contain unique
gateway aliases, validated by the admin service. `/v1/models` filters by these permissions, including
only enabled entries. Requests using `provider/upstream_model` or a mock failure suffix resolve to the
same canonical alias before checking permissions. Denied models return 403; unknown models return 404. Disabled primaries are skipped in favor
of their configured allowed fallback chain. Models whose provider lacks a key remain discoverable; execution skips them and tries allowed
fallbacks, returning 503 with Retry-After when no target can serve the request.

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
validation (400), unknown resources (404), conflicts (409), and body limits (413). An exhausted gateway deadline
maps to 504; all-blocked deployments to 503 with Retry-After; other upstream failures to 502;
bad requests to 400; and malformed responses to 502 when no eligible fallback succeeds. Unexpected exceptions return generic 500 responses with no details.
Only retryable provider errors receive retries; auth misconfiguration can immediately fall back.

`X-Request-ID` compatibility is preserved: valid caller strings are echoed, otherwise generated.
A valid UUID in `X-Gateway-Request-ID` is preserved; missing or invalid values generate a UUID,
reused as `request_logs.id`. Inserts use `ON CONFLICT (id) DO NOTHING`: duplicate IDs keep the
first record rather than failing a batch. Use a fresh UUID for each request. Failed batches are
retried in independent per-record transactions so malformed records cannot discard healthy rows.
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
| GET | `/admin/usage` | Paginated aggregates, including fallback_rate and avg_attempts |
| GET | `/admin/requests/{id}/attempts` | Ordered attempt trail (admin only) |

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
(exclusive), and `group_by=day|model|provider|tenant|deployment`. Dates require a timezone; day buckets use UTC.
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
Failed streams contribute zero tokens/cost, even if some output was delivered. TTFT measures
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

### Phase 3 acceptance measurements

The final Linux Docker run passes **313 tests**, with **99.944%** total coverage and **100%** executor
coverage. Clean Phase 2 at `a44065b` passes 232 tests with 99.928% coverage using the same dependencies.
Windows passed the 312-test full suite followed by all 38 executor tests after the final status edge
case was added. Ruff, formatting, and strict mypy pass; Linux equivalents also pass. Migration `0002`
was applied to the development stack and the official SDK demo completed normal and streaming
requests through `mock-primary`. CI retains its Python 3.11/3.12/3.13 matrix, adds the executor's 90%
coverage gate, and exercises the mock fallback chain in the Compose smoke test. Hosted CI has not
been submitted or observed from this workspace.

A measured 50 ms request deadline returned 504 in **64.372 ms** for normal requests and **55.186 ms**
for streaming (warm-auth Linux TestClient wall time; server times 53.61/52.22 ms). The deadline starts
at ingress, including body reads and authentication. Wall time includes test harness/scheduling and
cancellation cleanup. Deterministic unit tests separately verify exact budget boundaries without sleeps.

The original loopback HTTP benchmark was repeated on this Windows host using the unchanged
`scripts.benchmark`: five trials per mode, 200 requests per trial, concurrency 20, warm authentication,
zero mock latency, real PostgreSQL, coverage disabled. Values are medians across trial summaries:

| HTTP measurement | Phase 2, logging off | Phase 3, logging off | Phase 2, logging on | Phase 3, logging on |
| --- | --- | --- | --- | --- |
| Mean latency (ms) | 291.196 | 158.562 | 320.926 | 256.035 |
| p50 (ms) | 196.661 | 137.347 | 252.152 | 207.397 |
| p95 (ms) | 797.685 | 387.847 | 801.542 | 584.465 |
| Throughput (req/s) | 66.355 | 120.908 | 58.419 | 75.354 |

Each version persisted **1,005/1,005** enabled log rows, with zero drops/failures. The versions ran
sequentially, and the shared Windows host showed substantial drift. The apparent HTTP improvement
cannot be attributed to the executor and does **not** establish negative or zero overhead. These are
separate local measurements, not directly comparable to the historical Linux results above.

A supplementary diagnostic alternates the Phase 2 gateway source and current gateway in the same
process, sharing current mock/registry/schema code, with five pairs of 200 requests at concurrency 20.
It excludes HTTP, auth and persistence to focus on execution policy. Median mean latencies were
**0.615 ms** (Phase 2) and **1.573 ms** (Phase 3); median p50s were 0.344/0.897 ms and p95s
2.858/4.218 ms. The paired mean difference was **+0.566 ms**, with a 95% Student-t interval of
**[-0.573, 1.705] ms**. Five noisy pairs do not establish a precise overhead bound or zero cost.
This diagnostic is supplemental, not a substitute for the HTTP comparison.

Raw trials are in `backend/benchmark-phase2-local.json`, `backend/benchmark-phase3.json`, and
`backend/benchmark-executor-paired.json`. `backend/phase3-verification.json` records the acceptance
checklist, measured deadline values, validation scope and caveats. Reproduce the HTTP run with the
existing benchmark command above. The supplemental command works in bash and PowerShell (replace
the path with a detached checkout of `a44065b`):

```sh
uv run --directory backend --frozen python -m scripts.benchmark_executor --phase2-source /path/to/phase2/backend
```

## 12-phase roadmap

1. Foundation and unified gateway - complete.
2. Multi-tenancy, API keys, request logging and cost tracking - complete.
3. Retries, timeouts and fallback - complete.
4. Load balancing and circuit breaker - implemented here.
5. Rate limiting and budgets.
6. Exact and semantic caching.
7. Cache safety and invalidation.
8. Model routing.
9. Evaluation and quality-checked cascading.
10. Observability.
11. Admin dashboard.
12. Benchmarking and hardening.

## Deferred to later phases

Rate limits/budgets; response caches,
embeddings, cache invalidation; model routing policy; evaluations/cascades; metrics/tracing and
Prometheus/Grafana; dashboard; broad benchmarking/production hardening; monthly log partitioning,
retention automation, and durable logging. Redis is unused. The small auth lookup cache and narrow
logging benchmark are explicit Phase 2 requirements, not implementations of later roadmap phases.

## Phase 4 deployment health design

Health is passive and in memory **per API process**. Workers and instances have independent
circuit states, in-flight limits, EWMA samples and admin overrides. A configured concurrency limit
is per worker, not a fleet-wide limit. Restarting clears this state. `HealthStateStore` is an
asynchronous protocol so a future shared implementation can replace it without executor changes.
Redis remains unused in Phase 4.

```mermaid
stateDiagram-v2
    [*] --> CLOSED
    CLOSED --> OPEN: failure threshold / 429 / authentication error / disable
    OPEN --> HALF_OPEN: cooldown expires and user request admitted
    OPEN --> HALF_OPEN: last-resort user probe
    HALF_OPEN --> OPEN: probe fails (increased cooldown)
    HALF_OPEN --> CLOSED: consecutive successful probes
    OPEN --> CLOSED: admin enable or reset
    CLOSED --> CLOSED: successful response or complete stream
```

Normal cooldown doubles after each trip, up to its configured maximum, and resets after sustained
successful traffic. Rate limits have a short separate cooldown honoring capped Retry-After;
authentication errors have a long separate cooldown. Request-caused 4xx errors and client
cancellations do not count as failures. Streams count as successful only on normal completion.
No background health requests are sent.

### Deployments and selection

```mermaid
flowchart TD
    A[Resolve model and tenant allow-list] --> B[Requested model deployments]
    B --> C[Exclude disabled, unavailable, open or saturated routes]
    C --> D[Order with the model balancing strategy]
    D --> E[Atomic slot and half-open probe admission]
    E --> F[Attempt under existing deadline and attempt caps]
    F -->|retryable failure| G[Different deployment of same model first]
    G -->|model attempts exhausted| H[Next allowed model in static fallback chain]
    F -->|complete response or normal stream end| I[Record outcome and release slot]
    F -->|error, timeout, cancellation or disconnect| I
    E -->|all blocked| J[One last-resort user probe: earliest cooldown]
    J -->|failure or admission unavailable| K[OpenAI-style 503 with Retry-After]
```

The selector retains excluded open/saturated routes as admission-only candidates; they receive no
ordinary traffic. The executor rechecks admission atomically before dispatch. This prevents a
selection/admission race from exceeding concurrency or half-open limits. Configured disabled routes,
missing credentials and manual disable are never bypassed. If capacity/probe slots are exhausted,
last-resort admission waits up to `HEALTH__LAST_RESORT_WAIT_SECONDS` (within the original request
deadline); a slot that remains unavailable produces 503. Last resort never exceeds a configured
concurrency/probe limit or the existing total attempt cap. It is counted/logged as `last_resort`
only when an attempt is admitted. Cooldown bypass is deliberate: a request can recover service
before a conservative passive cooldown expires, at the cost of one protected user probe per request.

Retry-After is the earliest remaining eligible circuit cooldown, rounded up to whole seconds with
a minimum of one; the HTTP header retains the existing `RETRY_AFTER_MAX_SECONDS` cap. It is a
retry hint, not a reservation. With no credentials or no enabled routes, there is no safe candidate
to probe and the response is 503 without an upstream call. Once a stream is committed it is never
restarted, including when it was the last-resort probe. Client-visible stream errors remain SSE
errors followed by `[DONE]`. Phase 4 intentionally changes all-open terminal statuses from the
Phase 3 502/429 policy to 503; a 429 cooldown also moves immediately to another route/model.

```yaml
models:
  - name: llama-pool
    input_price_per_1m: 0.59
    output_price_per_1m: 0.79
    tier: medium
    context_window: 131072
    enabled: true
    balancing: least_inflight
    # fallbacks: [another-registered-model]
    deployments:
      - id: groq-east
        provider: groq
        upstream_model: llama-3.3-70b-versatile
        api_key_env: GROQ_EAST_API_KEY
        base_url: https://api.groq.com/openai/v1
        weight: 3
        enabled: true
        max_concurrency: 20
        label: east
      - id: groq-west
        provider: groq
        upstream_model: llama-3.3-70b-versatile
        api_key_env: GROQ_WEST_API_KEY
        weight: 1
        input_price_per_million: 0.60
        output_price_per_million: 0.80
```

Deployment IDs must be globally unique, including implicit legacy IDs (the gateway model alias).
Explicit real-provider deployments require a valid environment variable name. Missing or blank keys
warn and mark that deployment unavailable; no key value enters the registry or admin response.
Supply custom key variables in the process/container environment. The legacy provider settings still
read `.env`. Adapters have separate credentials, headers and URLs and share the app's HTTP pool.
Prices default to the model's Decimal prices; overrides use the `*_price_per_million` names above.
Migration `0003` adds nullable `deployment_id` to attempts and final request logs, and can be downgraded.
Historical rows retain null. `X-Gateway-Deployment` identifies the serving route; all Phase 3 response
headers and the requested alias in the response body remain supported.

| Strategy | Behavior |
| --- | --- |
| `weighted_round_robin` | Smooth deterministic weighted schedule, stable declaration-order tie breaks |
| `weighted_random` | Weighted sampling without replacement for each request's candidate order |
| `least_inflight` (default) | Random two-choice comparison of in-flight/weight; randomized ties |
| `latency_ewma` | Prefer lower successful total latency, or content TTFT for streams; cold routes sampled first; random exploration |

Weights target selection shares for the two weighted strategies. P2C balances concurrent work and
EWMA favors measured latency; neither promises weighted request shares. Their distributions depend
on overlap, latency and exploration. A single implicit deployment retains the original provider,
upstream name and price resolution, with Phase 4 health admission applied. Candidate eligibility
still enforces canonical tenant permissions and the Phase 3 approximate context pre-flight.

The supplied `mock-balanced` example includes two healthy routes weighted 3:2, a slow route and a
seeded flaky route, plus a fallback to `mock-echo`. It needs no upstream keys. To exercise it:

```bash
export GATEWAY_MODEL=mock-balanced
uv run --directory backend python ../examples/openai_client_demo.py
curl http://localhost:8000/admin/deployments -H "Authorization: Bearer $ADMIN_TOKEN"
curl -X POST http://localhost:8000/admin/deployments/mock-east/disable -H "Authorization: Bearer $ADMIN_TOKEN"
```

```powershell
$env:GATEWAY_MODEL = 'mock-balanced'
uv run --directory backend python ../examples/openai_client_demo.py
$adminHeaders = @{ Authorization = "Bearer $env:ADMIN_TOKEN" }
Invoke-RestMethod http://localhost:8000/admin/deployments -Headers $adminHeaders
Invoke-RestMethod -Method Post http://localhost:8000/admin/deployments/mock-east/disable -Headers $adminHeaders
```

Replace `disable` with `enable` or `reset-circuit` to force-close/reset the circuit. Overrides are
runtime only, affect the serving process only, and disappear on restart. Enabling cannot override a
YAML-disabled model/deployment or create missing credentials. Admin state includes per-state transition
counters, last-resort/attempt/error/byte/chunk counters, bounded recent outcomes, EWMA, in-flight/probe
counts and time remaining. `last_state_change` is local monotonic-clock seconds, not a wall timestamp.
`GET /admin/usage?group_by=deployment` groups persisted usage by the final deployment, including a
null group for historical/undispatched requests. Existing ADMIN_TOKEN authentication protects all routes.

### Phase 4 configuration reference

Settings use nested environment names (`HEALTH__...`) and validate on startup. All durations below
are seconds. Defaults require no additional environment variables.

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `MOCK_ENABLED` | true | Enable mock adapters and their YAML scripts |
| `HEALTH__ENABLED` | true | Circuit admission/tripping switch; false is intended for benchmark comparison; slot tracking remains active |
| `HEALTH__CONSECUTIVE_FAILURES` | 3 | Hard failures to trip |
| `HEALTH__WINDOW_SIZE` | 100 | Maximum eligible outcomes in the count-based sliding window |
| `HEALTH__MINIMUM_REQUESTS` | 10 | Minimum outcomes before checking window failure rate |
| `HEALTH__FAILURE_RATE` | 0.5 | Window failure fraction that trips |
| `HEALTH__COOLDOWN_SECONDS` | 10 | Initial hard-failure cooldown |
| `HEALTH__MAX_COOLDOWN_SECONDS` | 300 | Maximum exponential hard-failure cooldown |
| `HEALTH__HEALTHY_RESET_SECONDS` | 60 | Sustained healthy period before resetting trip backoff |
| `HEALTH__PROBE_CONCURRENCY` | 1 | Strict maximum concurrent half-open/forced probes |
| `HEALTH__PROBE_SUCCESSES` | 2 | Consecutive successful probes required to close |
| `HEALTH__RATE_LIMIT_SECONDS` | 1 | 429 cooldown when Retry-After is absent |
| `HEALTH__RATE_LIMIT_MAX_SECONDS` | 30 | Maximum 429 cooldown including Retry-After |
| `HEALTH__AUTH_COOLDOWN_SECONDS` | 300 | Separate authentication-error cooldown |
| `HEALTH__LAST_RESORT_WAIT_SECONDS` | 0.1 | Maximum admission wait when capacity/probe slots are occupied |
| `HEALTH__EWMA_ALPHA` | 0.2 | New sample contribution to latency EWMA |
| `HEALTH__EXPLORATION_PROBABILITY` | 0.05 | EWMA random exploration probability |

Every deployment setting is shown in the YAML example; `id`, `provider`, `upstream_model` are required,
`api_key_env` is required for real providers, `weight` defaults to 1, `enabled` to true, and
`base_url`, `max_concurrency`, `label`, and both price overrides are optional. Model `balancing`
defaults to `least_inflight`; the `deployments` block is optional for legacy models. An enabled model
must declare at least one enabled deployment, even if credentials are currently unavailable.

Mock-only optional `mock` settings: `latency_ms=0` plus uniform `[0, random_latency_ms=0]` delay;
`failure_probability=0` with private `seed=0` RNG; `healthy_requests=null` followed by one
`unavailable_seconds=0` incident then recovery; `retry_after=null` for persistent rate limiting with
that Retry-After value. These settings are inactive when `MOCK_ENABLED=false`. Existing suffix/header
failure scripts remain supported. Clock, sleep and RNG injection make unit tests independent of real
sleeping. Production benchmarks deliberately use real time and loopback HTTP.

Reproduce all Phase 4 benchmarks in one session (same command in bash and PowerShell):

```sh
git worktree add --detach ../llm-gateway-phase3 ac3a502
uv run --directory backend --frozen python -m scripts.benchmark_phase4 --phase3-source ../../llm-gateway-phase3/backend
```

This alternates five Phase 3/4 pairs of 200 requests at concurrency 20, then measures 2,000 requests
per strategy and the same fixed passive incident with the breaker enabled/disabled in five alternating pairs. It uses the
same interpreter, worker command, loopback HTTP, payload, real test PostgreSQL and warm authentication
for both revisions. Raw per-request measurements, transition events, summaries and a paired 95% t
interval are saved in `backend/benchmark-phase4.json`. No coverage or simultaneous test workload
should run during measurement. The incident uses target offered load (80 req/s; actual timing is retained), a two-second failure
window, 5 ms healthy responses and 40 ms failed attempts, so retry latency is measurable.

### Phase 4 measured acceptance results

The local Linux Docker suite passes **349 tests** with **99.9562%** total coverage, above the
Phase 3 99.944% result. Health, balancing, executor and deployment provider construction have
**100% coverage**. Ruff, formatting and strict mypy pass. Migration `0003` passed an isolated
upgrade/downgrade/upgrade check. [Hosted implementation CI](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/47855066014)
passed Python 3.11/3.12/3.13 plus the Compose migration and official SDK smoke test. The branch's
latest hosted status is also reported with the delivered change.

One complete Windows session compared Phase 3 `ac3a502` and the Phase 4 gateway source at `f8e80cb`.
Both revisions used the same interpreter/dependencies, worker, warm auth, logging, PostgreSQL,
loopback HTTP and high-resolution selector loop. The loop uses perf_counter time/resolution:
default Windows asyncio may wake sub-15.6-ms timers early under active I/O, which invalidated an
earlier incident run. Final figures below exclude interrupted runs, retained separately as
`benchmark-phase4-interrupted*.json`. These local measurements do not predict production capacity;
the measurement loop is explicit and may differ from a production server's default event loop.

Happy path: five alternating pairs, 200 requests per trial, concurrency 20, no failures and zero
mock latency. Table entries are medians of the five trial summaries.

| Measurement | Phase 3 | Phase 4 |
| --- | ---: | ---: |
| Mean latency (ms) | 65.616 | 63.830 |
| p50 (ms) | 51.446 | 47.733 |
| p95 (ms) | 145.926 | 142.360 |
| Throughput (req/s) | 292.969 | 300.618 |

The paired mean-latency difference was **-1.234 ms**, with a 95% Student-t interval of
**[-5.700, 3.232] ms**. It is **not statistically distinguishable from zero**. This is not evidence
of negative overhead or equivalence; five pairs are a small, noisy local sample.

Distribution: 2,000 requests per strategy over three deployments weighted 3:2:1; zero mock latency.

| Strategy | Deployment 0 | Deployment 1 | Deployment 2 | Weighted nominal shares |
| --- | ---: | ---: | ---: | --- |
| `weighted_round_robin` | 50.00% | 33.35% | 16.65% | 50.00 / 33.33 / 16.67% |
| `weighted_random` | 47.30% | 35.60% | 17.10% | 50.00 / 33.33 / 16.67% |
| `least_inflight` | 33.75% | 32.95% | 33.30% | 50.00 / 33.33 / 16.67% |
| `latency_ewma` | 52.30% | 10.40% | 37.30% | 50.00 / 33.33 / 16.67% |

The weighted strategies fall within three binomial standard errors per share at N=2,000. Random
sampling deviated by up to **2.7 percentage points**, which is visible rather than rounded away.
The deterministic 12,000-draw unit test separately passes a two-percentage-point tolerance. P2C and
EWMA do not target weighted request shares: zero-latency mocks leave little concurrent work for
P2C to balance, while EWMA follows quantized local timing and exploration. Their shares should not
be read as a weighted-random correctness test.

Failover/recovery: five alternating enabled/disabled pairs, two deployments, target offered load
80 req/s (actual starts retained; Windows scheduling lowers achieved rate), failure window t=1..3 s,
healthy latency 5 ms and failing attempts 40 ms. Medians across five trials per mode:

| Measurement | Breaker enabled | Breaker disabled |
| --- | ---: | ---: |
| Client error rate during incident | 0.00% | 0.00% |
| First failed attempt to OPEN (ms) | 74.677 | N/A |
| Extra p95 versus pre-incident latency (ms) | 7.418 | 46.491 |
| Recovery to first returned traffic (ms) | 69.657 | 29.422 |
| Failed upstream attempts per trial | 6 | 57 |

Both modes served requests through retries, so no client-error-rate advantage is claimed. The
measured benefit is fewer failed upstream attempts and lower extra p95; cooldown slightly delays
rediscovery. Every enabled trial recovered to CLOSED with zero in-flight/probe slots. All
**14,024/14,024** expected benchmark log rows persisted, with zero drops, write failures or client
errors. These are descriptive incident measurements, not a confidence-bound guarantee for production.

Raw per-request data, trial summaries and transition events: `backend/benchmark-phase4.json`.
Compact benchmark summary: `backend/phase4-benchmark-summary.json`. Acceptance checklist and
caveats: `backend/phase4-verification.json`. Full local test output: `backend/phase4-test-output.txt`.
`benchmark-phase4.failure.json` is the preserved failure diagnostic from an earlier interrupted
session, not the outcome of the complete final session.

| Acceptance criterion | Result |
| --- | --- |
| 1. Weighted distribution and legacy configuration | PASS with documented Phase 4 health-status changes |
| 2. Isolation and recovery | PASS |
| 3. Client, rate-limit and auth outcomes | PASS |
| 4. All-down behavior | PASS; last-resort admission preserves concurrency/deadline limits |
| 5. In-flight correctness | PASS |
| 6. Retry and fallback | PASS |
| 7. Admin and secrecy | PASS |
| 8. Benchmarks | PASS; complete-session raw JSON retained |
| 9. Prior behaviors and local/hosted checks | PASS |
| 10. Documentation and scope | PASS |


## Phase 5: rate limits and budgets

```mermaid
flowchart LR
    A[Authenticate] --> R[Atomic key + tenant RPM / TPM reservation]
    R --> B[Monthly tenant budget reservation]
    B --> E[Execute retries / fallbacks once per client request]
    E --> C[Reconcile actual tokens and cost]
    C --> L[Best-effort request log]
```

Token buckets refill continuously using Redis TIME. Capacity is the effective limit times
`RATE_BURST_MULTIPLIER` (default 1). Admission checks all four buckets before writing any;
rejection consumes nothing. Each key inherits its nullable setting from the tenant, then the global
default. The tenant aggregate independently uses tenant override then global default. Zero explicitly
means unlimited; null means inherit. TPM reserves the prompt byte estimate plus requested max_tokens
or the configured default, capped to the primary context window. Reconciliation refunds unused tokens
or creates debt for an underestimate, capped above at capacity. Retries consume no extra allowance. Redis admission is bounded by the remaining ingress deadline
and reduces the time left for execution; expiration before admission completes returns 504 without
starting a provider attempt.
The six X-RateLimit headers report the scope with least remaining allowance (zero denotes unlimited).
Reset is seconds until full refill. Absolute RPM and TPM burst capacities may be set independently. Retry-After is integer seconds until admission could succeed;
a reservation larger than burst capacity requires reducing max_tokens or increasing the limit.

Monthly budgets are USD, matching model prices and request_logs.cost. Python Decimal converts costs
to integer units of 0.00000001 USD; Redis uses HINCRBY and Lua compares integer strings, never
INCRBYFLOAT or floating point currency. Admission reserves prompt and output costs using the highest
prices across the permitted fallback chain and enabled deployments. Success reconciles the final
successful attempt; failure refunds, while partial failed/cancelled streams charge byte-estimated
usage and mark usage_estimated. Provider charges for unsuccessful attempts remain unknown.

Budget state progresses through ok, warning (configured percentages), exceeded (100%). Soft mode
continues serving in all states. Hard mode rejects new admission at 100% with insufficient_quota;
hard-blocked is an enforcement condition over exceeded, recorded as hard_block_started. In-flight
requests finish normally. Estimates can cross the budget, so overshoot is bounded by outstanding
reservations **only when actual costs do not exceed estimates**; estimator inaccuracies or upstream
charges unknown to the gateway invalidate a strict monetary bound. The optional budget header emits
warning/exceeded only. Threshold events are recorded once per tenant/month/kind/threshold, including
null thresholds, using a Redis outbox and PostgreSQL NULLS NOT DISTINCT uniqueness. Outbox delivery is acknowledged
only after the database commits; a concurrent new event invalidates the acknowledgment. Bounded
SCAN pages discover pending events and expirations even after budget removal or month rollover,
while acknowledged outboxes avoid repeated database writes.

Reservations expire after RESERVATION_TTL_SECONDS and are released by the reaper or the next budget
operation. Maximum stuck reservation time while Redis and the worker are healthy is TTL plus reaper interval
plus one sweep's processing time (up to another sweep per 1,000 expired reservations). Late completions still charge actual
spend. A crashed request whose upstream billed tokens but never logged usage cannot be reconstructed.
The completed-request idempotency ledger expires with its period after 62 days of inactivity.
Budget periods use the HTTP ingress timestamp, matching request_logs.created_at even when admission
crosses UTC midnight. Month rollover selects a new UTC period key; no reset scheduler is required.

```mermaid
stateDiagram-v2
    [*] --> ok: new UTC ingress month
    ok --> warning: warning threshold reached
    ok --> exceeded: 100 percent reached
    warning --> exceeded: 100 percent reached
    state "hard blocked (exceeded + hard policy)" as hard_blocked
    exceeded --> hard_blocked: next admission with hard enforcement
    hard_blocked --> exceeded: enforcement changed to soft
    warning --> ok: reservation refund below thresholds
    exceeded --> warning: reservation refund below 100 percent
    hard_blocked --> ok: new month or sufficient budget increase/refund
```

Thresholds include reservations. Reconciliation can return any state to ok when usage falls below
all thresholds; a new month uses independent keys. The hard-blocked node is the enforcement condition,
while the stored/header state remains exceeded.

### Redis key schema

All keys start with configurable REDIS_PREFIX, default lgw. `{tenant-uuid}` is a Redis Cluster hash tag;
all keys in each script share that slot. The current pool targets a standalone Redis deployment;
hash tags prepare the scripts for a future cluster client.

| Key suffix after `<prefix>:{tenant-uuid}` | Type / TTL |
| --- | --- |
| `:rpm`, `:tpm` | tenant token bucket hashes; max(reservation TTL, deadline+60, burst multiplier*120) seconds |
| `:key:<key-uuid>:rpm`, `:key:<key-uuid>:tpm` | key token bucket hashes; same TTL (extended to preserve any token debt until refill) |
| `:rate-reservation:<request-uuid>` | reserved tokens string; same TTL, deleted on reconcile |
| `:budget:YYYY-MM:counter` | exact spend/reserved integer strings and state; 62 days |
| `:budget:YYYY-MM:reservations`, `:expiry` | request cost hash and expiry sorted set; 62 days |
| `:budget:YYYY-MM:done`, `:events`, `:delivered` | idempotency hash, durable event outbox and delivery acknowledgment; 62 days |
| `:budget:YYYY-MM:counter:lock` | rebuild owner token; 30 seconds |

`<prefix>:auth-invalidation` is a pub/sub channel (no stored key). Scripts load on startup, execute
with EVALSHA, and fall back to EVAL after SCRIPT FLUSH. Redis AOF uses appendfsync everysec and the
redis_data named volume. On counter loss, a lock holder rebuilds SUM(cost) from current UTC month
request_logs and retains live reservations. Logs are best-effort and rebuilt totals may undercount.
Hourly reconciliation records drift; above tolerance it records reconciled_adjustment and raises
Redis to a larger DB sum. It preserves larger Redis spend because lost log rows are not refunds.
Repeated adjustments are counted/logged; the schema records at most one adjustment event per period.

### Configuration

Durations are seconds; environment variables use the uppercase setting name.

| Setting | Default | Meaning |
| --- | --- | --- |
| REDIS_URL | redis://127.0.0.1:56379/0 | Redis URL (Compose uses redis:6379) |
| REDIS_PREFIX | lgw | Namespace; braces prohibited |
| REDIS_POOL_SIZE | 100 | Maximum connections including pub/sub |
| REDIS_COMMAND_TIMEOUT | 0.025 | Whole command deadline, including script fallback |
| REDIS_CONNECT_TIMEOUT | 0.025 | Socket connect timeout |
| REDIS_FAIL_OPEN | true | Serve through Redis outage |
| REDIS_ERROR_THRESHOLD | 3 | Consecutive failures before local guard opens |
| REDIS_COOLDOWN_SECONDS | 1 | Skip period, then automatic probe; log rate limit |
| DEFAULT_RPM / DEFAULT_TPM | 0 / 0 | Global defaults, zero unlimited |
| RATE_BURST_MULTIPLIER | 1 | Bucket capacity divided by effective limit |
| DEFAULT_RPM_BURST / DEFAULT_TPM_BURST | unset | Optional independent absolute burst capacities, override multiplier |
| RESERVATION_DEFAULT_MAX_TOKENS | 1024 | Output reservation when max_tokens absent |
| RESERVATION_TTL_SECONDS | 120 | Budget reservation lifetime; set above request deadline |
| RESERVATION_REAPER_INTERVAL | 10 | Reap expirations and persist outbox interval |
| BUDGET_RECONCILE_INTERVAL | 3600 | Compare counters with DB |
| BUDGET_DRIFT_TOLERANCE | 100 | Integer currency units before adjustment event |
| BUDGET_HEADER_ENABLED | true | Emit X-Gateway-Budget-State when non-ok |
| REJECTED_LOG_PER_KEY_MINUTE | 10 | Individual rejection logs per key per process per UTC minute |

Rejection sampling bounds the writer queue under repeated-key attacks. Additional rejections increment
`rejection_logs_suppressed`; total `rate_limited` and skipped-accounting counts are local service counters.
The sampler's bounded map can evict entries under many-key attacks. /admin/usage rate_limited_count
counts persisted sampled rows, not all rejected traffic. Structured Redis errors are logged at most
once per cooldown; health-guard skips are counted without additional network calls.

| Failure | Default fail-open | Fail-closed |
| --- | --- | --- |
| Redis down/slow at startup | starts, readyz degraded, HTTP 200 | starts, readyz not_ready, HTTP 503 |
| Redis down/slow during admission | serve; skip limits/accounting and count | clear redis_unavailable 503 |
| Redis down during final reconciliation | serve; count failed reconcile, reservation expires | served response retained; count failed reconcile |
| Recovery | probe after cooldown, enforce automatically | each admission retries Redis |

Admin requires ADMIN_TOKEN. GET/PUT `/admin/tenants/{id}/rate-limits` and
`/admin/keys/{id}/rate-limits` accept rpm_limit/tpm_limit (nullable integers).
GET/PUT `/admin/tenants/{id}/budget` accepts monthly_budget (decimal string or null),
enforcement (soft/hard), and warn_thresholds (integers 1..100, sorted and deduplicated).
GET `/admin/budgets?state=warning&offset=0&limit=50` filters then paginates configured tenants.
GET `/admin/budget-events` accepts tenant_id, kind, period (UTC timestamp), offset, limit.
POST `/admin/tenants/{id}/budget/reconcile` returns Redis/DB/drift integer units. Missing entities
return 404; invalid limit/budget payloads return 422. Budget GET explicitly reports accounting_available
false during fail-open outages, so its zero placeholder spend must not be interpreted as authoritative.

### Deferred to later phases

Caching (6), cache safety (7), routing (8), evaluation/cascading (9), observability (10), dashboard (11),
and benchmarking features (12) are deferred. Phase 5 validation benchmarks are included only as
verification. Circuit breaker state remains per-process. Auth invalidation is best-effort pub/sub
with TTL fallback. Usage persistence, token estimates, crash accounting, and Redis AOF durability
are approximate; budgets are operational controls, not invoices or a billing ledger.


### Phase 5 verification commands

The Lua, concurrency, rebuild, and pub/sub tests require real Redis from Docker Compose; no fake
Redis implementation is used. Run on the same stack as PostgreSQL. These commands work in bash
and PowerShell (create gateway_test only once on a fresh volume):

```sh
docker compose up --detach --wait postgres redis
docker compose exec -T postgres createdb -U gateway gateway_test
uv sync --directory backend --frozen --python 3.12
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests scripts ../examples
uv run --directory backend --frozen pytest
# Linux verification on Windows, including the same real Redis tests:
docker compose --profile test run --build --rm tests
```

Reproduce Phase 5 measurements with no simultaneous local tests or other benchmarks:

```sh
git worktree add --detach ../llm-gateway-phase4 1d6a473
uv run --directory backend --frozen python -m scripts.benchmark_phase5 --phase4-source ../../llm-gateway-phase4/backend
```

Both shells use the same commands. There was no Phase 4 tag, so 1d6a473 is the committed Phase 4
baseline. The runner alternates five pairs of 200 requests at concurrency 20, with identical models,
prices, warm authentication, logging, database, interpreter, measurement loop and HTTP workers.
Phase 5 enables generous RPM/TPM limits and a USD 100000 budget. It then tests 500-request bursts
over two real API processes sharing Redis, continuously offers 20 req/s while killing/restarting the
Compose Redis service, and checks a known-cost workload with failures and cancelled streams.
**The outage experiment deliberately stops the development Compose Redis service.** Use an isolated
stack; do not run against shared infrastructure. Raw request-level results are saved in
backend/benchmark-phase5.json. Temporary benchmark settings containing credentials are removed
with their temporary directory; raw results contain no keys.


### Phase 5 measurements and review notes

The final Windows/Docker Desktop session measures gateway commit 0c7f2c5. It uses an explicit
**250 ms Redis command/connect timeout**, 40 warmup requests per worker, pool size 100, and a
0.1-second maintenance interval for both revisions (Phase 4 ignores Redis-only settings). This differs
from production defaults of 25 ms and a 10-second maintenance interval. The first default-25-ms session
activated fail-open during local connection/load spikes: 494 of 500 accuracy responses skipped rate
enforcement. Its incomplete raw data remains in `backend/benchmark-phase5-default25ms-incomplete.json`
and is **not** an accuracy or overhead result. Calibrate deadlines to event-loop/Redis latency:
shorter fail-open deadlines trade enforcement availability for serving availability. Earlier complete
measurements remain in Git history; these tables use the final-source session throughout.

Five alternating pairs, 200 requests per trial, concurrency 20. The table pools the 1,000 measured
requests per revision; throughput is total requests divided by total measured time:

| Measurement | Phase 4 | Phase 5 |
| --- | ---: | ---: |
| Mean latency (ms) | 60.707 | 289.695 |
| p50 latency (ms) | 42.962 | 268.541 |
| p95 latency (ms) | 160.802 | 544.186 |
| Throughput (req/s) | 309.160 | 67.434 |

The paired mean-latency increase is **228.988 ms**, with a 95% Student-t interval of
**[159.508, 298.467] ms**. It is statistically distinguishable from zero in this session. This is
substantial measured overhead; no low-overhead or production-readiness latency claim is made. Five
local pairs are a small sample, and these Windows/Docker results do not predict production capacity.
Each measured Phase 5 happy-path response was checked for active rate enforcement rather than
silently including fail-open traffic.

| Two-process burst, same key / tenant, 500 requests | Observed | Allowed |
| --- | ---: | ---: |
| 100 RPM, burst 100, 6.314 seconds | 110 admissions | 110 including refill |
| 200 TPM, burst 200, 6.018 seconds | 106 admissions / 212 actual tokens | 220 tokens including refill |

Neither accuracy experiment had 5xx errors or skipped rate enforcement in its response headers.
The deterministic fixed-clock Redis test admits exactly 100 of 500 contenders, so refill is not
confused with excess instantaneous burst capacity.

Outage: continuous offered load 20 req/s; actual starts averaged roughly 16-17 req/s. Redis was killed,
held for three seconds, and restarted. Kill command through confirmed availability took
**6.448 seconds**, including Docker restart time.
There were **0/251 client errors** overall,
including **0/105** during the outage. p95 was **149.892 ms** before
and **266.252 ms** during the outage, a rise of
**116.36 ms**. Limits resumed **0.640 seconds**
after Redis became reachable. Serving availability passed; negligible added tail latency was **not**
established. This uses the explicit 250 ms timeout, not the 25 ms production default.
Forced reconciliation returned Redis spend 777300 versus database
805500 integer units: **-28200 units ($-0.000282)**
of drift. Reconciliation records the adjustment and raises an undercounted Redis value.

| Known-cost workload: 20 successes, 5 failures, 5 cancelled streams | USD | Drift from expected |
| --- | ---: | ---: |
| Expected from mock prices and defined partial-stream estimator | 0.00011500 | 0 |
| Redis committed spend | 0.00011500 | 0 |
| request_logs SUM(cost) | 0.00011500 | 0 |

Raw request-level data: `backend/benchmark-phase5.json`. Compact tables:
`backend/phase5-benchmark-summary.json`. Cancelled-stream expected cost uses the defined byte estimator;
it is not a real provider invoice. Redis spend is not lowered to incomplete logs; upward adjustment
to a larger database sum always records drift above tolerance.

Ruff, formatting and strict mypy pass. Migration 0004 passed isolated upgrade / downgrade to 0003 /
upgrade verification. The final-source local Linux suite passed **400 tests** with
**99.9662% total coverage** (all new modules 100%), above Phase 4's
99.9562%. A focused Windows run passed 24 tests. Paid-log rebuild, negative-drift adjustment,
ingress-deadline preservation, and final totals are recorded in `backend/phase5-test-output.txt`
and `backend/phase5-verification.json`.
[Hosted source CI](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/48003910391) passed Python
3.11, 3.12, 3.13 plus Compose migration/official-SDK smoke tests. Latest branch CI is reported at delivery.

Review the estimate-based hard-budget bound: admission can reserve past the budget, then blocks new
requests until reconciled. The bound by in-flight reservations assumes actual usage does not exceed
those estimates. A strict invoiced-cost bound would require stronger upstream usage bounds or stopping
requests already in flight, conflicting with the prescribed behavior. Budgets default to soft;
unknown provider charges for failed attempts remain outside this ledger.
