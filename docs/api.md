# Gateway API

The [OpenAPI schema](openapi.json) is the route and payload reference. The running API serves its schema at `/openapi.json` when documentation is enabled. Set an OpenAI client's base URL to the gateway's `/v1` path and use a generated gateway key as its bearer token. For the local BYOK profile this is `http://localhost:8001/v1`. See [SDK and command-line integration](api-integration.md).

| Endpoint | Behavior |
| --- | --- |
| `GET /v1/models` | Lists model aliases available to the authenticated tenant. |
| `POST /v1/chat/completions` | Accepts chat messages and a model alias. An enabled tenant can use `auto` for rules routing. `stream: true` returns server-sent events. |
| `POST /v1/cache/invalidate` | Gateway extension. Invalidates tenant-authorized cache scopes. |
| `GET /healthz`, `GET /readyz` | Liveness and dependency readiness. |

The gateway accepts `X-Request-ID` for correlation. Use the response's server-generated `X-Gateway-Request-ID` to locate the logged request. A client correlation ID provides no retry deduplication.

| Headers | Use |
| --- | --- |
| Request `X-Gateway-Cache-Control`, `X-Gateway-Cache-Tags`, `X-Gateway-Cache-TTL` | Cache directives, labels and TTL subject to tenant and model policy. |
| Request `X-Gateway-Route-Policy`, `X-Gateway-Route-Tier` | Optional automatic routing hints subject to tenant policy. |
| Request `X-Gateway-Cascade-Control` | Can opt a request out with `off`. |
| Response `X-Gateway-Cache`, `X-Gateway-Cache-Reason`, `X-Gateway-Cache-Age` | Cache outcome and optional diagnostics. |
| Response `X-Gateway-Model`, `X-Gateway-Provider`, `X-Gateway-Deployment`, `X-Gateway-Attempts`, `X-Gateway-Fallback-Used` | Selected execution target and retry/fallback details where available. |
| Response `X-Gateway-Route-Model`, `X-Gateway-Route-Tier`, `X-Gateway-Route-Policy`, `X-Gateway-Router-Version` | Routing decision where available. |
| Response `X-Gateway-Cascade`, `X-Gateway-Cascade-Steps`, `X-Gateway-Quality-Verdict`, `X-Gateway-Budget-State` | Cascade, evaluation and budget diagnostics where available. |

Administrator routes under `/admin` accept an operator bearer token or valid backend-issued admin session bearer. They cover tenants, keys, rate limits, budgets, cache settings and invalidation, routing and quality settings, deployment overrides, request history, audit, analytics and system status. Session operations are under `/auth/admin`. Keep operator credentials out of tenant clients. See the [security boundaries](security.md), [operations runbook](operations-runbook.md) and [client examples](../examples/).
