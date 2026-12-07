# LLM Gateway — Phase 1

An async, text-chat gateway exposing OpenAI-compatible completions, SSE streaming, and model
discovery over OpenAI, Groq, Gemini, and a deterministic local mock. Provider requests use httpx
directly. The official OpenAI SDK is used only in tests and examples.

## Architecture

```mermaid
flowchart LR
    Client[Application / OpenAI client] --> HTTP[FastAPI + request ID]
    HTTP --> Auth[Master-key auth dependency]
    Auth --> Gateway[Gateway service]
    YAML[Validated models.yaml] --> Gateway
    Gateway --> Registry[Configured provider registry]
    Registry --> Mock[MockProvider]
    Registry --> OpenAI[OpenAI adapter]
    Registry --> Groq[Groq adapter]
    Registry --> Gemini[Gemini adapter]
    OpenAI --> Pool[Shared async HTTP connection pool]
    Groq --> Pool
    Gemini --> Pool
    Pool --> APIs[Provider APIs]
    Infra[Compose infrastructure, unused in Phase 1] --- PG[(PostgreSQL + pgvector image)]
    Infra --- Redis[(Redis)]
```

The gateway resolves only registry entries, selects one configured provider, and normalizes its
response. It never retries, chooses an alternative model, or silently substitutes mock for a real
provider. Request and response `model` fields retain the client's model name. The transport has no
auth, tenant, persistence, or routing policy responsibilities.

## Setup

Prerequisites: Docker Engine/Desktop with Compose v2.24+, and GNU Make. Python 3.11+ and
[uv](https://docs.astral.sh/uv/) are needed for local development and SDK examples.

```sh
# No .env or provider credentials needed for this development stack.
make up
curl http://localhost:8000/readyz
```

The API listens on `127.0.0.1:8000`, with hot reload. PostgreSQL and Redis have healthchecks,
persistent volumes, and no published host ports. All three services must be healthy before
`make up` completes. No migrations run and no database connections are made. The pgvector image
includes the extension; creating a database extension belongs to a later migration.

The development master key is `local-dev-key`. To configure a different key or real providers:

```sh
cp .env.example .env
# Edit .env, then recreate the API container:
make up
```

Every setting is documented in `.env.example`. Settings load the repository-root `.env` for local
execution; process environment variables take precedence. Compose loads the optional `.env` and
fixes `MODELS_PATH` to its mounted registry. `API_PORT` changes the host port. The example script
reads process environment variables; export your customized master key before running it.

```sh
uv sync --directory backend --frozen --python 3.12
make run-local
# In another terminal:
uv run --directory backend python ../examples/openai_client_demo.py
make lint typecheck test
make down
```

On Windows PowerShell, use `Copy-Item .env.example .env`. If GNU Make is unavailable, use:

```powershell
docker compose up --build --detach --wait
uv run --directory backend --frozen uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload --no-access-log
uv run --directory backend --frozen ruff check . ../examples
uv run --directory backend --frozen ruff format --check . ../examples
uv run --directory backend --frozen mypy app tests ../examples
uv run --directory backend --frozen pytest
docker compose down
```

Run either Docker or the local server on port 8000, or choose another port for one of them.
The default key and infrastructure passwords are public development values; configure your own
for a shared deployment. `.env` is ignored by Git and excluded from the Docker build context.

## API examples

```sh
curl http://localhost:8000/v1/models \
  -H 'Authorization: Bearer local-dev-key'

curl http://localhost:8000/v1/chat/completions \
  -H 'Authorization: Bearer local-dev-key' -H 'Content-Type: application/json' \
  -d '{"model":"mock-echo","messages":[{"role":"system","content":"Be concise"},{"role":"user","content":"Hello"}],"temperature":0.2,"max_tokens":100}'

curl -N http://localhost:8000/v1/chat/completions \
  -H 'Authorization: Bearer local-dev-key' -H 'Content-Type: application/json' \
  -d '{"model":"mock/echo","messages":[{"role":"user","content":"Hello"}],"stream":true}'
```

Use `curl.exe` in PowerShell. The supported request fields are `model`, `messages`, `temperature`,
`max_tokens`, `top_p`, `stop`, and `stream`. Messages contain a role and text content. Unknown extra
fields are accepted and ignored; this phase does not implement tools, multimodal content, JSON
output modes, or multiple choices. Each upstream stream is consumed incrementally without buffering
the whole answer. Successful streams use OpenAI chunks and end with `data: [DONE]`.

Health endpoints are unauthenticated. `/healthz` checks liveness; `/readyz` reports provider
configuration, not upstream reachability or key validity. `/v1/models` lists enabled registry models,
including models whose provider is not configured; requesting one returns 503. All `/v1` API routes
require `Authorization: Bearer <GATEWAY_API_KEY>` using constant-time comparison. `AuthContext`
and `authenticate(request)` isolate the temporary master-key scheme for Phase 2.

Send `X-Request-ID` to correlate a request. IDs containing 1–128 ASCII letters, digits, `.`, `_`,
`:`, or `-` are retained; others are replaced. Every HTTP response includes the ID. JSON logs contain
safe request metadata, never prompts, bodies, authorization headers, or upstream error messages;
configured keys are additionally redacted. Uvicorn access logging is disabled by supplied commands.

All errors have `{"error":{"message":"...","type":"...","param":null,"code":"..."}}`.
Validation errors use 400, unknown models 404, gateway authentication failures 401, and unexpected
failures 500. No exception details or stack traces are included in responses.

| Provider failure | HTTP status | Retryable metadata |
| --- | --- | --- |
| Timeout / upstream 408 or 504 | 504 | true |
| Rate limit / upstream 429 | 429 | true |
| Network error / upstream other 5xx / provider unconfigured | 503 | true |
| Upstream request rejection / other 4xx | 400 | false |
| Upstream authentication / 401 or 403 | 502 | false |
| Malformed response or truncated stream | 502 | false |

`upstream_status_code` is preserved on normalized provider exceptions when available. Retryability
is metadata only. Upstream auth failures use 502 because the client's gateway credential may be
valid. Errors before the first stream chunk retain their HTTP status; after headers are sent, an
SSE `data: {"error":...}` event followed by `[DONE]` reports a failure with HTTP 200. Consumers must
treat an error event as failure. Client disconnects cancel upstream work and close its HTTP response,
including disconnects while waiting for the first chunk. Connect/read timeouts are per provider;
read timeout measures inactivity, not total request duration.

## Model registry

`backend/models.yaml` is validated during app startup; malformed YAML, invalid fields, duplicate
aliases or qualified IDs, missing files, and empty registries prevent startup.

```yaml
models:
  - name: mock-echo                 # unique gateway alias, no slash/whitespace
    provider: mock                  # openai | groq | gemini | mock
    upstream_model: echo            # unique within this provider
    input_price_per_1m: 0            # nonnegative illustrative USD metadata
    output_price_per_1m: 0
    tier: small                     # small | medium | powerful
    context_window: 8192            # positive integer
    enabled: true
```

Clients can use an alias or `provider/upstream_model`. Arbitrary unregistered upstream models are
rejected. Disabled entries cannot be resolved or listed. Prices and capability metadata are stored
but unused; sample prices are illustrative and must be reviewed before cost tracking. Model
availability also depends on the account. Restart after changing the YAML file.

To switch providers, change only the request's `model` to `mock/echo`, `openai/gpt-4o-mini`,
`groq/llama-3.3-70b-versatile`, or `gemini/gemini-2.5-flash`. Configure the corresponding provider key;
the gateway base URL and gateway key remain unchanged. For the SDK demo, set `GATEWAY_MODEL`.

## Provider interface and choices

```python
class LLMProvider(ABC):
    async def complete(self, request: ProviderRequest) -> NormalizedResponse: ...
    def stream(self, request: ProviderRequest) -> AsyncGenerator[NormalizedChunk, None]: ...
```

Concrete `stream` implementations are async generators, a closable `AsyncIterator`. `ProviderRequest`
holds the validated chat request, resolved upstream ID, and optional mock-only failure injection.
An adapter must close upstream resources on generator close/cancellation, preserve usage and finish
reasons, and raise our `ProviderError` hierarchy. Its constructor receives the lifespan-managed shared
httpx client, credentials, endpoint, and connect/read timeouts. The client is closed on shutdown.

All three real adapters use OpenAI-compatible endpoints: [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions),
[Groq compatibility](https://console.groq.com/docs/openai), and
[Gemini compatibility](https://ai.google.dev/gemini-api/docs/openai). This shares the HTTP/SSE transport
without a provider SDK. OpenAI/Groq system messages pass through. Gemini's endpoint maps system
instructions and finish reasons to its native protocol; our adapter maps `developer` to `system`.
Standard finish reasons and token usage are validated; Groq's `x_groq.usage` extension is supported.
Stream usage is optional and requested with `stream_options.include_usage`; missing full-response
usage is treated as a malformed response rather than inventing token counts. Unknown finish reasons
and malformed/truncated streams fail explicitly.

To add a provider: implement `LLMProvider`, normalize errors, add typed settings and `.env.example`
entries, register the adapter only when its key is configured, extend the registry provider literal
and readiness list, add model entries, and add respx success/error/stream/cancellation tests. These
are explicit extension points, with no dependency on a database or future routing policy.

Mock responses echo the last user message with a fixed prefix, stable request-derived IDs, normal
timestamps, whitespace-based fake token counts, and configurable latency. `max_tokens` and `stop`
are applied to mock text; sampling controls have no effect on the deterministic mock. Inject failures
using `X-Mock-Failure: timeout` or a model suffix such as `mock/echo:timeout`. Supported values:
`timeout`, `rate_limit`, `unavailable`, `bad_request`, `auth_error`, `malformed_stream`. The latter
fails after a valid initial chunk when streaming. Failure headers never affect real providers.

## Verification

`make lint typecheck test` runs Ruff, strict mypy (application, tests, example), and pytest. Tests
use mock or respx only and need no real keys. Coverage is enforced at 85% across providers,
registry, and gateway. Tests include provider error normalization, API errors/auth, model-only
provider switching, SDK interoperability, and raw ASGI disconnects that verify cancellation and
HTTP response closure. CI runs these checks on Python 3.11/3.12/3.13 and boots the Compose stack.
An actual paid-provider smoke test requires your credentials and a supported registered model.

## 12-phase roadmap

1. **Foundation and unified gateway** — implemented here.
2. Multi-tenancy, API keys, usage logging.
3. Retries and fallback.
4. Load balancing and circuit breaker.
5. Rate limiting and budgets.
6. Exact and semantic caching.
7. Cache safety and invalidation.
8. Model routing.
9. Evaluation engine and quality-checked cascading.
10. Observability.
11. Admin dashboard.
12. Benchmarking and hardening.

## Deferred to later phases

Database/Redis usage and migrations; tenants and per-tenant keys; persistent usage and cost logging;
retries and fallback; load balancing and circuit breakers; rate limits and budgets; caching,
embeddings, cache safety and invalidation; policy-based routing; evaluations and quality cascades;
metrics/tracing; dashboard; benchmarking and production hardening. No working-looking stubs for
these features are exposed. Structured request logging belongs to this foundation phase.
