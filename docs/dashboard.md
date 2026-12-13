# Dashboard implementation

Phase 11 is in progress. Milestone 1 is not yet complete; there is no dashboard
service or tenant portal to start yet.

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
