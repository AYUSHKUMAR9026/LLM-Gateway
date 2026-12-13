# Dashboard implementation

Phase 11 is in progress. Milestone 1 is not yet complete; there is no dashboard
service or tenant portal to start yet.

The current backend implementation and acceptance evidence are tracked in the
[checkpoint report](../backend/eval/reports/dashboard/qualification.md). It does
not certify completion of Milestone 1. The million-row read-endpoint samples are
saved in [aggregation.json](../backend/eval/reports/dashboard/aggregation.json).

## Start the backend checkpoint

From the repository root in bash (build again to install the Argon2 dependency):

```bash
WITH_SEMANTIC=false docker compose up -d --build postgres redis redis-cache api
docker compose exec api alembic upgrade head
docker compose exec api python -m app.cli create-admin --username administrator
```

In PowerShell:

```powershell
$env:WITH_SEMANTIC = 'false'
docker compose up -d --build postgres redis redis-cache api
docker compose exec api alembic upgrade head
docker compose exec api python -m app.cli create-admin --username administrator
```

The API is at http://localhost:8000 and OpenAPI documentation at
http://localhost:8000/docs. There is no dashboard web service yet. These commands
do not create demo traffic; the requested `demo-data` CLI is still pending.

## Backend authentication

Apply migration 0011 before using session authentication. Existing static
`ADMIN_TOKEN` clients remain supported. Create an administrator interactively
from the repository root (the same commands work in bash and PowerShell):

```sh
docker compose exec api alembic upgrade head
docker compose exec api python -m app.cli create-admin --username administrator
```

For a local Python installation, in bash or PowerShell:

```sh
uv sync --directory backend --frozen
uv run --directory backend alembic upgrade head
uv run --directory backend python -m app.cli create-admin --username administrator
```

Passwords are prompted twice and cannot be passed as command-line arguments.
They must contain 12–1024 characters and are hashed with Argon2id. Password
verification and hashing use worker threads. Login returns a 256-bit opaque
bearer credential; PostgreSQL stores only its SHA-256 hash. Never expose these
credentials in browser JavaScript. Milestone 2 will keep them in an httpOnly
cookie through server-side Next.js handlers.

Sessions expire after `ADMIN_SESSION_IDLE_SECONDS` (1800 by default) or
`ADMIN_SESSION_LIFETIME_SECONDS` (43200), whichever occurs first. Password
changes revoke every session, including the current one, requiring login again.
Sessions are also individually revocable through `/auth/admin/sessions/{id}`.
Disabled administrators cannot authenticate.

Login uses the existing Redis sliding-window limiter independently for source
IP and normalized username. Limits default to 30 and 10 per minute respectively
(`ADMIN_LOGIN_PER_IP`, `ADMIN_LOGIN_PER_USERNAME`). Redis infrastructure failures
follow `REDIS_FAIL_OPEN`; the default is fail-open. Database-backed backoff still
applies during Redis failures: after five failures the delay doubles from one
second to a maximum of fifteen minutes. Unknown users and locked or disabled
users receive the same credential failure response; non-throttled requests
always run password verification. Source IP is the direct peer address; forwarded
headers are not trusted. A future BFF shares a peer-IP allowance unless deployed
behind explicitly configured trusted proxy handling.

Authenticated mutations under `/admin/*` and session mutations under
`/auth/admin/*` are audited before response headers are sent. Audit records use
the authenticated username or `static-admin-token`, never an identity supplied
through a header. They include route template, method, target identifier where
present, outcome, request ID, direct peer IP and optional `X-Admin-Reason` (500
characters maximum). Request bodies, passwords, tokens and response bodies are
never read by the audit middleware. Do not put secrets in a reason. Audit storage
errors fail the admin response; existing mutations and audit inserts currently
use separate transactions, so an audit storage failure may follow a committed
mutation. The console must not automatically retry a non-idempotent mutation.

These additions do not call Redis or authenticate dashboard sessions on proxy
endpoints. The audit middleware immediately passes through non-admin requests.

## Milestone gates

### Dashboard read APIs

The backend exposes `/admin/overview`, `/admin/savings`, `/admin/timeseries`,
`/admin/distribution`, `/admin/requests`, `/admin/requests/{id}`, and `/admin/audit`.
All accept either backend administrator sessions or the existing static token.
The overview includes previous-period KPIs and relative percentage deltas (null
when the previous value is zero or absent), and flags demo-prefixed tenants.

Analytics use hourly rollups only. Their `from` and `to` timestamps must include a
timezone and align to UTC hours, with a positive range of at most 93 days. Ranges
are half-open: `from <= hour < to`. Defaults cover the preceding 24 complete UTC
hours. Returned window metadata identifies the source and eventual consistency.
Timeseries support hour/day intervals, a metric and optional grouping; distribution
supports model, provider, tier, cache status, outcome, tenant and route engine.
Both support `limit` (1–100), `offset`, and `has_more`. Timeseries omit empty buckets;
clients must distinguish missing data from measured zero.

The request browser and audit viewer instead use keyset pagination ordered by
`created_at DESC, id DESC`. Pass the opaque `next_cursor` as `cursor`; there is no
offset. Newer inserts do not shift subsequent pages or duplicate existing rows.
This is a live browser, not a database snapshot across pages: backdated inserts,
deletes and updates may change the visible set. Request filtering supports tenant,
requested model alias, provider, final/routed tier, status, cache status, cascade
outcome, route engine, error type, minimum latency and arbitrary timezone-aware
time ranges. Request projections never select prompt or response columns, even
if content logging was enabled previously. Details include attempts, cascade
steps, judge calls, routing and cache metadata; historical limit/budget snapshots
are explicitly null because earlier phases did not retain them.

### Savings and rate definitions

The savings response also returns these definitions. Costs are decimal currency
amounts with eight decimal places. The notional baseline sums the cost of each
request's final prompt/completion tokens using the first enabled model
alphabetically at the highest tier allowed for that tenant. Per-request baseline
cost is rounded to eight decimal places. Prices and allowed models are read when
rolling up; registry or policy changes do not reconstruct historical prices.

- `cache_saved_cost`: sum of recorded `saved_cost` on hits only.
- `routing_cascade_savings`: baseline minus cache savings minus actual total cost,
  including discarded cascade attempts and judge calls.
- `total_savings`: cache savings plus routing/cascade savings, equal to baseline
  minus actual total cost. This decomposition avoids counting cache savings twice.
- `savings_percent`: total savings divided by baseline, multiplied by 100. Null
  when the baseline is zero; negative savings are retained.
- `quality_pass_rate`: recorded accepted verdicts divided by all recorded accept,
  reject and uncertain verdicts. This is not a correctness probability.
- `cache_hit_rate`: hits divided by hits plus misses (cache-eligible requests).
  `cache_hit_rate_all` divides hits by all logged requests; skips are included only
  in this second denominator.
- `escalation_rate`: logs with more than one cascade step divided by all logs.
- `error_rate`: logs with error status divided by all logs, including persisted
  admission rejections. Existing rejection sampling means this is not a count of
  every rejected inbound request.
- Latency percentiles interpolate within cumulative histogram buckets. Error is
  bounded by the containing bucket's width, not a fixed relative tolerance.
  Quantiles falling in the overflow bucket above 60 seconds are null.

Example: a baseline of 1.40, cache savings of 0.20 and total actual cost of 0.45
produce routing/cascade savings of 0.75 and total savings of 0.95 (67.86%).

### API schema

The committed contract is [openapi.json](openapi.json). The common gateway error
envelope is documented for validation, authentication, missing resources,
throttling and server failures. CI checks schema drift on every Python runtime.
From the repository root, the same commands work in bash and PowerShell:

```sh
uv run --directory backend --frozen python -m scripts.export_openapi
uv run --directory backend --frozen python -m scripts.export_openapi --check
```

Commit a regenerated schema with every API contract change. Existing generic
dictionary responses in older admin endpoints still require typed-contract
refinement before the backend milestone can be declared complete.

The rollup schema and CLI are available for backend development (no periodic job
is enabled yet). Apply migration 0013 for reconciliation of changed logs. In bash
or PowerShell, after upgrading migrations:

```sh
uv run --directory backend python -m app.cli rollup --since 2026-12-01T00:00:00+00:00
```

The job commits batches of at most 10,000 source rows. A transaction-scoped
PostgreSQL advisory lock serializes workers; a processed-ID ledger is committed
atomically with counter updates. It discovers late inserts without a timestamp
watermark. Repeating the command does not add the same source row twice. Raw logs
remain unchanged. Updates and deletes enqueue affected UTC hours through a database
trigger; the worker rebuilds each affected hour atomically before processing new
rows. Moving a log between hours queues both hours. The queue upsert locks an
existing notification so a writer racing a rebuild leaves another notification
after the rebuild commits. These triggers run in the asynchronous usage writer's
transaction, without any new proxy Redis calls or synchronous aggregation.
Queued hours use UTC even when an external database writer uses another timezone.
The `--since` bound applies to unprocessed source rows; queued corrections are
always reconciled, including corrections older than that bound.
Histogram buckets are cumulative and measured in milliseconds:
1, 5, 10, 25, 50, 100, 200, 300, 500, 1000, 2500, 5000, 10000, 30000, 60000, infinity.
Counts, tokens and source costs use exact integer/decimal sums.

The initial baseline calculation uses the lexicographically first enabled model
at the highest allowed tier, with the registry's model-level notional prices at
rollup time. It does not reconstruct historical registry changes. Cache-eligible
requests are recorded cache hits and misses; cache skips are excluded from this
denominator. Only hits contribute recorded saved cost. These semantics still
require API exposure, savings fixtures and qualification before the milestone is
complete. Periodic aggregation remains disabled until backend qualification.

1. Backend sessions and audit; incremental, idempotent hourly rollups under a
   PostgreSQL advisory lock; typed analytics and keyset request-browser APIs;
   synthetic demo data; committed OpenAPI; million-row endpoint measurements.
2. Next.js admin console with BFF authentication, CSRF checks, exact dependency
   pins, generated client, complete admin pages and Compose integration;
   component/security tests, Playwright, accessibility and production measurements.
3. Optional tenant portal only after both prior milestones are fully green.

No milestone is considered complete until its required checks and measurements
pass or measured shortfalls are explicitly reported. The portal is not started.
