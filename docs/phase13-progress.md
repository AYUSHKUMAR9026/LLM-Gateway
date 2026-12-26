# Phase 13 — self-service BYOK

## Starting revision

- Feature branch: `phase13-self-service-byok`
- Base: `7611e3f04d4db9dee13651e4d4facbc8c9495116` (origin/main, merge of PR #5).
- Release candidate `6002d4faac00b139877c048cda611bc25764a8fd` is an ancestor.
- Pre-existing untracked `.vscode/` is preserved.

## Milestones

| Milestone | Scope | Status |
| --- | --- | --- |
| 13A | Customer identity, registration, workspace provisioning, sessions, email lifecycle | Core implemented and focused tests passed |
| 13B | Encrypted connections, tenant-scoped resolution, verification, routing and cache isolation | Core implemented and mock-backed tests passed |
| 13C | Customer management APIs and dashboard | Implemented; browser and API validation passed |
| 13D | Playground, onboarding, public site and integration examples | Core implemented and browser workflow passed |
| 13E | Administrator controls, suspension, documentation and closeout | Implemented; hosted backend validation passed |

Use existing tenant entities, Argon2 authentication, Redis admission, provider adapters,
registry, executor, cache generations, analytics and dashboard patterns.
No real provider calls or manual performance benchmarks are part of validation.

## Resume

Inspect `git status --short --branch` and `git log -5 --oneline` from the repository root.
Continue qualification on the feature branch. Migration 0015 adds customer accounts, memberships,
sessions, action tokens, and the tenant credential mode. Customer registration is
disabled by default. The customer pages are available at `/signup`, `/customer-login`,
`/verify-email`, `/forgot-password`, `/reset-password`, and `/dashboard`.

### Initial 13A checkpoint evidence

- Isolated containers: phase13-postgres (55433), phase13-redis (56381),
  phase13-cache (56382). Existing developer/demo databases were untouched.
- Migration 0015 upgraded, downgraded to 0014, and upgraded again on the new database.
- Authentication and admin regression tests plus OpenAPI checks: 16 passed.
- Ruff check and format check passed. Generated OpenAPI and configuration drift checks passed.
- Dashboard TypeScript passed; lint reported one warning. Full validation remains pending.
- Local strict mypy encountered NumPy stub syntax incompatible with its Python 3.11 target.
- Hosted CI and pushing were pending at this checkpoint.

PowerShell focused test command (run from backend):

```powershell
$env:TEST_DATABASE_URL = 'postgresql+asyncpg://gateway:phase13-test-password@127.0.0.1:55433/gateway_test'
$env:REDIS_URL = 'redis://127.0.0.1:56381/0'
$env:CACHE_REDIS_URL = 'redis://127.0.0.1:56382/0'
$env:REDIS_COMMAND_TIMEOUT = '1'
$env:REDIS_CONNECT_TIMEOUT = '1'
uv run pytest tests/test_customer_auth.py tests/test_admin_auth.py tests/test_dashboard_openapi.py -o addopts='' -q
```

Bash equivalent (run from backend):

```bash
TEST_DATABASE_URL=postgresql+asyncpg://gateway:phase13-test-password@127.0.0.1:55433/gateway_test \
REDIS_URL=redis://127.0.0.1:56381/0 CACHE_REDIS_URL=redis://127.0.0.1:56382/0 \
REDIS_COMMAND_TIMEOUT=1 REDIS_CONNECT_TIMEOUT=1 \
uv run pytest tests/test_customer_auth.py tests/test_admin_auth.py tests/test_dashboard_openapi.py -o addopts='' -q
```

### Subsequent implementation

The feature branch now includes customer-owned provider connections with
AES-256-GCM encryption and versioned AAD, connection verification, provider model
intersection, scoped execution with shared HTTP pools, connection health identity,
cache configuration fingerprints and fail-closed BYOK admission. Migrations
0016–0018 add encrypted connections, internal playground accounting identities
and customer cache audit scope. Customer and admin APIs and dashboard pages
cover provider and key management, model settings, request/usage analytics,
playground, integration, profile, sessions, deletion requests and suspension.
The mock-only Compose override and customer Playwright specification have been added.

### Updated evidence

- Focused mock-backed tests, admin authentication regressions, OpenAPI and
  mocked HTTP credential isolation passed (27 tests). Focused coverage for
  seven new customer/BYOK API and service modules was 91% (901 statements,
  81 uncovered); encryption was 100%.
  The existing combined coverage gate has not been relaxed.
- The mock demo fallback, deterministic quality cascade, concurrency and
  hard budget test passed. Account profile, session revocation and deletion
  request regression tests also passed.
- Full strict mypy passed in a clean temporary environment (257 source files).
- Frontend TypeScript, ESLint, six existing unit tests, production build and
  28-asset bundle secret scan passed.
- Clean migration and populated legacy migration upgrade/downgrade/upgrade
  succeeded. A legacy tenant retained operator ownership and its active key.
- The customer Playwright onboarding, provider replacement and enable/disable,
  gateway key creation, streaming playground, nonzero usage rollup, accessibility
  scan and administrator suspension passed (1 browser test). Screenshots are
  linked in [customer dashboard](customer-dashboard.md) and
  [administrator guide](administrator-guide.md).
- All five existing administrator Playwright console tests passed on a separate
  operator-managed Compose stack, including accessibility and security checks.
- The full backend collection contained 2,255 tests before the latest additions.
  The full Windows backend test run is in progress.
- The direct local Next server command was rejected by the execution tool's
  policy. The isolated Compose browser validation succeeded.
- Branch push succeeded. The first push started the existing hosted performance
  smoke automatically. Cancellation was attempted but unavailable. The workflow's
  HTTP/k6 smoke step now excludes the Phase 13 branch, matching the existing
  release candidate exemption. Deterministic performance tool tests remain.

### Resume and closeout checkpoint (2026-12-26)

- Hosted dashboard, mock quickstart, Markdown links and performance workflow
  passed on `e5f2c918dc07c386d05dcd2809ae114647d668e8`. The k6 step was skipped.
  Backend CI failed on the legacy schema-inventory assertion (2,254 passed,
  one failed, seven skipped on the logged runner; 98.74% runtime coverage).
- Fixed the old table inventory test and expanded customer authentication,
  workspace authorization, provider failure and encryption regression tests.
- Migration 0019 introduces default/fallback model preferences and administrator
  workspace policy overrides. Implemented per-workspace restrictions, bulk
  keyring re-encryption, analytics by credential mode/provider, UTC usage
  filters, request connection names, and aggregate latency and budget views.
- The first focused run of updated code recorded 43 passed and one concurrent
  registration failure caused by Redis unavailability during concurrent local
  load. New customer modules measured 1,004 of 1,007 statements covered. Added
  remaining targeted cases and increased the test-only Redis timeouts, followed
  by a new focused run.
- Strict mypy passed (258 files), frontend TypeScript and lint passed, and all
  six frontend unit tests passed before the final budget/overview additions.
- The subsequent three focused retests passed, including concurrent registration,
  workspace restrictions and keyring rotation. Strict mypy, formatting, OpenAPI
  and generated configuration/API drift checks passed on application commit
  `9961c2556ca3fac2fd72afd8cea147791fc3faf9`.
- Hosted backend [CI run 51941460294](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/51941460294)
  passed on Python 3.11, 3.12 and 3.13, including Compose and offline routing.
  Python 3.12 reported 2,263 passed, 7 skipped and 10,670 of 10,714 runtime
  statements covered (99.5893%). Combined coverage was 10,713 of 10,714
  statements (99.9907%), exceeding the existing 99.9808% threshold. Mock
  quickstart, Markdown links and performance workflows passed, with k6 skipped.
- Production dashboard build and client bundle scan passed (28 assets). The
  hosted console job passed. The customer browser job detected an ambiguous
  model-selection locator after the new preferences UI was introduced. The
  locator was updated and the isolated Playwright customer onboarding test,
  including accessibility and administrator suspension, passed in 31.1s.
  All six customer/administrator screenshots were refreshed using that run.
- Migration 0019 upgraded the existing isolated demo database successfully.
  The hosted suite also exercised clean and populated schema migration round
  trips. Local offline routing tests passed (2 tests).
- Local full backend attempts were affected by host suspension and isolated
  Redis setup. The admin lifecycle test that failed on the suspended run passed
  on isolated retest. The completed Docker run `phase13-full-final`, containing
  an archive of the exact application source and explicit test Redis endpoints,
  reported 2,262 passed, seven skipped and one failed in 25m04s. The failure was
  the existing `test_disconnect_during_backoff[False]` test's two-second
  coordination watchdog; that specific case passed on isolated retest.
  Runtime coverage was 99.59%, and local combined Windows offline/Linux runtime
  coverage passed the unchanged 99.9808% gate at 99.9907% (one historical
  uncovered statement, in `app/eval/finalize.py`). All customer API and BYOK
  service modules achieved 100% statement coverage. Collect the full logs
  using `docker logs phase13-full-final`; runtime coverage data is stored at
  `/tmp/phase13-runtime.coverage` in that container.
- All triggered workflows passed on `bcc5206b02072e03ecbb254dc49a797ace596582`:
  [backend](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/51951419929),
  [dashboard](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/51951419793),
  [mock quickstart](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/51951419887),
  and [Markdown links](https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/51951419794).

### Pending qualification and limitations

- The entire local functional suite ran, with one existing timeout-sensitive
  case passing on a targeted rerun. A single uninterrupted all-green local
  invocation remains unverified. Hosted backend and combined coverage passed.
- Production SMTP integration qualification and operator-managed retention/purge
  policy are deployment responsibilities. Semantic serving, experimental ML
  routing and optional LLM judging are disabled for BYOK workspaces.
- No real-provider integration calls have been made.

## Acceptance checklist

Statuses reflect mock-backed functional qualification. Real-provider execution
and production email delivery are separate manual qualifications.

| # | Criterion | Status | Evidence |
| --- | --- | --- | --- |
| 1 | Self-service registration | PASS | Customer registration API and browser test |
| 2 | Automatic isolated workspace | PASS | Transactional provisioning and concurrent registration tests |
| 3 | Authentication lifecycle | PASS | Customer session, verification, password and reset tests |
| 4 | OpenAI, Gemini and Groq connections | PASS | Mock connection verification and mocked provider HTTP |
| 5 | Credential encryption | PASS | Authenticated encryption, rotation and database inspection tests |
| 6 | No plaintext retrieval | PASS | Masked API/administrator metadata and bundle scan |
| 7 | Gateway key management | PASS | Customer API and browser key workflow, revocation tests |
| 8 | Tenant-owned credential execution | PASS | Scoped credential and two-customer execution tests |
| 9 | Unconfigured model exclusion | PASS | Eligible registry and model-list tests |
| 10 | Tenant-scoped fallback | PASS | Mock Gemini/Groq fallback and model restriction tests |
| 11 | Cache, quality and budget | PASS | Exact cache isolation, quality cascade, hard budget and concurrency tests |
| 12 | Tenant-only analytics | PASS | Cross-tenant history and usage tests |
| 13 | Eligible models and settings | PASS | Model preferences, workspace policy and settings tests |
| 14 | Playground through gateway | PASS | Streaming browser workflow and admission/accounting tests |
| 15 | Developer integration examples | PASS | Customer integration page and API guide |
| 16 | Administrator customer controls | PASS | Customer management, provider disable and policy tests |
| 17 | Suspension and platform restrictions | PASS | Customer and admin browser plus policy enforcement tests |
| 18 | Operator-managed compatibility | PASS | Existing hosted backend and console suites |
| 19 | Cross-tenant security regressions | PASS | Two-customer isolation, credential substitution and authorization tests |
| 20 | Complete mock customer demo | PASS | Isolated Compose-backed browser workflow and demo registry |
| 21 | Documents and diagrams | PASS | Onboarding, architecture, security, deployment and API guides |
| 22 | Full local functional validation | PARTIAL | Full suite ran; one existing timeout passed on retest; combined coverage passed |
| 23 | Hosted CI | PASS | All workflows on the application and browser-test revision |

Real-provider integration: NOT RUN. Performance qualification: NOT RUN.

The public site is at `/welcome` to preserve the existing admin root and login
contract. See `docs/demo-guide.md` for the isolated BYOK Compose startup commands.

### Resume browser verification

The isolated Compose project used for screenshots and Playwright is
`phase13-browser`, with API port 8002 and dashboard port 3102. The existing
developer demo project and database were preserved. The browser test is
`dashboard/e2e/customer.spec.ts`. Set `PHASE13_BROWSER=1`, point
`DASHBOARD_E2E_URL` at the isolated dashboard, set Compose project/file variables
for that stack, and run the existing fixture script with `customer.spec.ts`.
Set `CUSTOMER_SCREENSHOTS=1` to capture the customer and admin images.

Run isolated PostgreSQL/Redis tests and update this file before each milestone commit.
Preserve the release candidate branch.
