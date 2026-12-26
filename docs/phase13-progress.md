# Phase 13 — self-service BYOK

## Starting revision

- Feature branch: `phase13-self-service-byok`
- Base: `7611e3f04d4db9dee13651e4d4facbc8c9495116` (origin/main, merge of PR #5).
- Release candidate `6002d4faac00b139877c048cda611bc25764a8fd` is an ancestor.
- Pre-existing untracked `.vscode/` is preserved.

## Milestones

| Milestone | Scope | Status |
| --- | --- | --- |
| 13A | Customer identity, registration, workspace provisioning, sessions, email lifecycle | Partial checkpoint |
| 13B | Encrypted connections, tenant-scoped resolution, verification, routing and cache isolation | Implemented core, qualification in progress |
| 13C | Customer management APIs and dashboard | Implemented core, qualification in progress |
| 13D | Playground, onboarding, public site and integration examples | Implemented core, browser qualification in progress |
| 13E | Administrator controls, suspension, documentation and closeout | Partial |

Use existing tenant entities, Argon2 authentication, Redis admission, provider adapters,
registry, executor, cache generations, analytics and dashboard patterns. Keep BYOK
gateway authentication closed until credential resolution is integrated and tested.
No real provider calls or performance benchmarks are part of validation.

## Resume

Inspect `git status --short --branch` and `git log -5 --oneline` from the repository root.
Continue 13A on the feature branch. Migration 0015 adds customer accounts, memberships,
sessions, action tokens, and the tenant credential mode. Customer registration is
disabled by default. The customer pages are available at `/signup`, `/customer-login`,
`/verify-email`, `/forgot-password`, `/reset-password`, and `/dashboard`.

### Current validation

- Isolated containers: phase13-postgres (55433), phase13-redis (56381),
  phase13-cache (56382). Existing developer/demo databases were untouched.
- Migration 0015 upgraded, downgraded to 0014, and upgraded again on the new database.
- Authentication and admin regression tests plus OpenAPI checks: 16 passed.
- Ruff check and format check passed. Generated OpenAPI and configuration drift checks passed.
- Dashboard TypeScript passed; lint reported one warning. Full validation remains pending.
- Local strict mypy encountered NumPy stub syntax incompatible with its Python 3.11 target.
- Hosted CI and pushing are pending. GitHub CLI currently lacks authentication.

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

- Focused mock-backed tests and mocked HTTP credential isolation passed (9 tests,
  including schema checks) before the latest auth and UI refinements.
- Strict mypy of the new service/API modules passed. A full strict typecheck
  in a clean temporary environment is in progress.
- Frontend TypeScript, ESLint, six existing unit tests, production build and
  28-asset bundle secret scan passed before the latest overview/E2E refinements.
- Clean migration and populated legacy migration upgrade/downgrade/upgrade
  succeeded. A legacy tenant retained operator ownership and its active key.
- The full backend suite and isolated browser validation are in progress.
- The direct local Next server command was rejected by the execution tool's
  policy. An isolated Compose build is being used for browser validation.

### Pending qualification and limitations

- Full local backend suite, combined coverage gate, exact final strict typecheck,
  full frontend build and browser checks, screenshot evidence and hosted CI.
- Additional comprehensive cross-tenant, all provider error and retry/fallback,
  cache/quality/budget and credential exposure regression cases.
- Production SMTP integration qualification, account-retention purge policy,
  bulk keyring re-encryption, platform-wide analytics split by credential ownership,
  advanced model tier/fallback controls and additional dashboard filters.
- No real-provider integration calls have been made.

The public site is at `/welcome` to preserve the existing admin root and login
contract. See `docs/demo-guide.md` for the isolated BYOK Compose startup commands.

Run isolated PostgreSQL/Redis tests and update this file before each milestone commit.
Preserve the release candidate branch.
