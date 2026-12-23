# Phase 11 admin dashboard

Follow the [demo guide](demo-guide.md#start-a-fresh-demo-stack) for Compose startup,
migration, and interactive administrator creation. The dashboard listens on
localhost port 3100 by default. If changing the published port with
`DASHBOARD_PORT`, also set `DASHBOARD_ORIGIN` to the browser-facing origin.
`DASHBOARD_PROMETHEUS_URL` and `DASHBOARD_GRAFANA_URL` configure the System page
links. Start the `observability` profile separately using the demo guide.

The dashboard's model view reads display fields from the same read-only
`backend/models.yaml` mounted by the API. Provider deployment state and
runtime overrides are loaded from the gateway. Keep provider credentials in
the gateway's environment. Apply model and credential changes by restarting
the gateway.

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
credentials in browser JavaScript. The Next.js BFF keeps them in an HttpOnly, SameSite=Strict cookie with
the Secure flag on production builds.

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
headers are not trusted. The BFF shares a gateway peer-IP allowance. The backend uses the direct
peer address to rate-limit login.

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

## Demo data

After applying migration 0014, seed a demo tenant and 64 content-free synthetic
request records in completed hours. The command updates rollups before
returning. It uses a revoked key record for the synthetic history, makes no
provider calls, and is idempotent for the same demo slug. It refuses a slug
owned by a regular tenant. The Overview banner uses the stored demo flag.

```sh
docker compose exec api python -m app.cli demo-data
```

The Playwright setup and hosted Dashboard workflow seed a fresh demo slug using
that command, then create an isolated administrator. The tests also perform
audited tenant and deployment mutations, so use a disposable Compose project.

Use bash:

```bash
export COMPOSE_PROJECT_NAME=dashboard-e2e WITH_SEMANTIC=false
docker compose --profile dashboard up -d --build --wait
cd dashboard
npm ci
npx --no-install playwright install --only-shell chromium
node scripts/run-compose-e2e.mjs
```

Use PowerShell:

```powershell
$env:COMPOSE_PROJECT_NAME = 'dashboard-e2e'
$env:WITH_SEMANTIC = 'false'
docker compose --profile dashboard up -d --build --wait
Set-Location dashboard
npm ci
npx --no-install playwright install --only-shell chromium
node scripts/run-compose-e2e.mjs
```

Use separate published ports for the dashboard, API, PostgreSQL, and both
Redis instances when another Compose stack is already running. Set `DASHBOARD_E2E_API` and `DASHBOARD_E2E_URL` to match the
published gateway and console URLs.

## Verify the frontend

The dashboard requires Node 26.15.0 and npm 12.2.3. TypeScript 5.9.3
satisfies the OpenAPI generator's TypeScript 5 peer dependency. ESLint
9.39.5 is pinned because the full Next.js lint preset still includes plugins
that declare ESLint 9 compatibility. From
`dashboard`, run these commands in bash or PowerShell.

```sh
npm ci
npm run lint
npm run typecheck
npm test
npm run check:api
npm run build
```

Run these commands from the repository root to regenerate the contract and client in bash or PowerShell.

```sh
uv run --directory backend --frozen python -m scripts.export_openapi
uv run --directory backend --frozen python -m scripts.export_openapi --check
npm --prefix dashboard run generate:api
npm --prefix dashboard run check:api
```

Commit the regenerated files with the API changes. The bundle check scans static assets for server
authentication material. Playwright also verifies browser storage, cookie
flags, origin and CSRF validation, session expiry handling, and the CSP.

## Savings and rate definitions

The savings response documents these definitions. Costs are decimal currency
amounts with eight decimal places. The notional baseline sums the cost of each
request's final prompt/completion tokens using the first enabled model
alphabetically at the highest tier allowed for that tenant. Cached responses use
their stored answer token counts. The asynchronous usage writer stores the
baseline cost at eight decimal places using the request's model access and the
gateway registry. Rollups reuse those snapshots. Historical rows without snapshots
use an estimate based on the registry and tenant policies at rollup time.
Savings details show baseline coverage across persisted requests and whether
the price source is snapshots, estimates, or a mix. Requests without baseline
pricing still contribute their actual cost.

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

## Backend rollup maintenance

Compose runs the rollup worker every 60 seconds by default. Set
`DASHBOARD_ROLLUP_INTERVAL_SECONDS` on the gateway to change the cadence.
Set it to `0` for manual rollups. Standalone gateway processes default to
manual rollups. Use `docker compose exec api python -m app.cli rollup` to run
one pass. Overview and System display the time when the last full pass
drained the available work. A `--since` backfill leaves that timestamp alone.
Migration 0014 queues existing hours so the worker can calculate their
coverage counters.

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

## Screenshots

These pages use the isolated gateway `demo-data` seed described above.

[Overview](images/dashboard-overview.png) ? [Tenants](images/dashboard-tenants.png) ?
[Models and Providers](images/dashboard-models.png) ? [Insights](images/dashboard-insights.png) ?
[Requests](images/dashboard-requests.png) ? [Audit](images/dashboard-audit.png) ?
[System](images/dashboard-system.png) ? [Account](images/dashboard-account.png)

## Performance measurements

Run the paired check on an idle, isolated Compose project with the rollup worker
active throughout both conditions. It records five Overview navigations and axe
rule counts, then measures five pairs with independently randomized idle and
loaded order. Each window sends 200 proxy requests at concurrency 20. The loaded
windows add two continuous authenticated Overview pollers. The report includes
mean latency and per-window p95, with 95% paired Student t intervals for the
loaded-minus-idle differences. The Playwright HTML report includes the raw
windows and pair order.

Run the benchmark from `dashboard` in bash.

```bash
DASHBOARD_MEASURE=1 node scripts/run-compose-e2e.mjs e2e/measure.spec.ts --reporter=list,html
```

Run the benchmark from `dashboard` in PowerShell.

```powershell
$env:DASHBOARD_MEASURE = '1'
node scripts/run-compose-e2e.mjs e2e/measure.spec.ts --reporter=list,html
Remove-Item Env:DASHBOARD_MEASURE
```

Overview coalesces concurrent reads for each of its three range presets and
keeps the gateway-wide snapshot in the dashboard process for up to 10 seconds.
The BFF still verifies the session on every Overview render. Mutations,
the request browser, the audit viewer and tenant-specific reads use the live API.

Overview refreshes every 30 seconds while the tab is visible. Set
`DASHBOARD_POLL_SECONDS` on the dashboard service to a larger whole number to
refresh less often. Hidden tabs pause the timer and start a new interval when
visible again. Other pages load data on navigation or user action.

```bash
export DASHBOARD_POLL_SECONDS=60
docker compose --profile dashboard up -d dashboard
```

```powershell
$env:DASHBOARD_POLL_SECONDS = '60'
docker compose --profile dashboard up -d dashboard
```

Capture the main pages in `docs/images` from `dashboard` in bash.

```bash
DASHBOARD_SCREENSHOTS=1 node scripts/run-compose-e2e.mjs e2e/screenshots.spec.ts
```

In PowerShell, set the environment variable before capture.

```powershell
$env:DASHBOARD_SCREENSHOTS = '1'
node scripts/run-compose-e2e.mjs e2e/screenshots.spec.ts
Remove-Item Env:DASHBOARD_SCREENSHOTS
```

### Paired local measurement with the periodic worker

The test used an isolated Docker Desktop stack on Windows with the gateway's
periodic rollup worker active in both conditions. The `demo-data` CLI seeded
the console. To reproduce the two-second worker cadence, apply the setting to
the running stack from the repository root before running the benchmark above.

```bash
DASHBOARD_ROLLUP_INTERVAL_SECONDS=2 docker compose --profile dashboard up -d api
```

```powershell
$env:DASHBOARD_ROLLUP_INTERVAL_SECONDS = '2'
docker compose --profile dashboard up -d api
```

| Proxy metric | Idle | With two pollers | Paired change, 95% interval |
| --- | ---: | ---: | ---: |
| Mean latency | 62.02 ms | 66.80 ms | +4.78 ms [−9.99, 19.55] |
| Mean of window p95s | 135.84 ms | 112.00 ms | −23.84 ms [−154.49, 106.82] |

All 2,000 timed requests succeeded. Each poller completed one to four reads
per loaded window. The rollup completion timestamp advanced during the
experiment. After the worker drained the queue, all 2,200 proxy requests
including warmup had baseline snapshots and rollup ledger entries. Both
intervals include zero, and the p95 interval spans sizable changes in either
direction.

### Earlier paired local measurement with the CLI rollup loop

The run used Windows and an isolated Docker Desktop Compose stack. The mock
fixture seeded the dashboard. The backend build at `cc8ac10` provides a one-shot
rollup command, so the run invoked it repeatedly with a two-second pause between
completions. To reproduce that workload, run the following in a separate terminal
from the repository root with the same Compose project in bash or PowerShell.

```sh
docker compose exec -T api timeout 240 sh -c 'while python -m app.cli rollup; do sleep 2; done'
```

| Proxy metric | Idle | With two pollers | Paired change, 95% interval |
| --- | ---: | ---: | ---: |
| Mean latency | 93.55 ms | 106.83 ms | +13.29 ms [−0.70, 27.27] |
| Mean of window p95s | 184.90 ms | 222.56 ms | +37.66 ms [−106.05, 181.37] |

Both point estimates show higher latency and both intervals include zero.
Each poller completed one to five reads per loaded window. The experiment
measured continuous reads and the CLI rollup loop on that revision.

### Previous local qualification

The production Linux build used Node 26.15.0 and npm 12.2.3. The dashboard
image runs as the non-root `node` user. The standalone application, including
static assets, occupies about 34.6 MiB in the container. Static assets occupy
1.09 MiB. Docker reported approximately 92.6 MiB for the runtime image.

Five Chromium Overview navigations against the seeded Compose stack had a
median TTFB of 38 ms, a median load event of 81 ms, and a median Largest
Contentful Paint of 80 ms. The accessibility run passed 20 applicable axe
rules with zero violations. Browser timings and axe rule counts are reported
directly without a composite Lighthouse score.

| Overview workload | Idle proxy p50 | Loaded proxy p50 | Paired p50 change, 95% interval | Idle proxy p95 | Loaded proxy p95 | Paired p95 change, 95% interval |
| --- | ---: | ---: | --- | ---: | ---: | --- |
| Live reads on every Overview load | 3.66 ms | 13.00 ms | +9.59 ms [7.21, 12.02] | 9.36 ms | 44.84 ms | +30.58 ms [20.83, 40.71] |
| Shared Overview snapshot | 3.35 ms | 4.83 ms | +1.57 ms [1.18, 2.00] | 6.50 ms | 9.59 ms | +2.02 ms [?0.30, 4.40] |

The paired estimate is the mean of the percentile differences within ten
alternating idle/load pairs. Each window used 25 sequential mock requests.
Loaded windows ran two continuous Overview readers on the same Docker Desktop
stack. The snapshot reduced the observed latency increase. The optimized
median still shows an increase in this test. The optimized p95 interval
includes zero. These measurements describe this local topology and workload.

## Contract limitations

The committed [OpenAPI schema](openapi.json) provides hourly analytics, request
and audit keyset pagination, and the administrator session endpoints. Existing
cache, quality, deployments, budget, and routing statistics responses include
some generic objects.

Aggregate windows align to UTC hours. Request and audit tables display the
exact UTC filter bounds applied by the API so event searches retain their
full timestamp precision. Request-scoped invalidation requires the original
request JSON and any cache or routing headers used to build its cache key.

## Deferred to later phases

Tenant portal, provider-key editing, public signup, email, billing, and SSO.
