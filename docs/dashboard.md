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

1. Backend sessions and audit; incremental, idempotent hourly rollups under a
   PostgreSQL advisory lock; typed analytics and keyset request-browser APIs;
   synthetic demo data; committed OpenAPI; million-row endpoint measurements.
2. Next.js admin console with BFF authentication, CSRF checks, exact dependency
   pins, generated client, complete admin pages and Compose integration;
   component/security tests, Playwright, accessibility and production measurements.
3. Optional tenant portal only after both prior milestones are fully green.

No milestone is considered complete until its required checks and measurements
pass or measured shortfalls are explicitly reported. The portal is not started.
