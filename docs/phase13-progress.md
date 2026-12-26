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
| 13B | Encrypted connections, tenant-scoped resolution, verification, routing and cache isolation | Pending |
| 13C | Customer management APIs and dashboard | Pending |
| 13D | Playground, onboarding, public site and integration examples | Pending |
| 13E | Administrator controls, suspension, documentation and closeout | Pending |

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

Remaining 13A work includes exhaustive session expiry, suspension, password change and
reset-expiration regression tests, frontend browser tests, email delivery hardening
and production configuration. BYOK gateway authentication is deliberately disabled
until 13B has tenant-scoped provider resolution. Existing operator credentials are
still available to operator-managed tenants.

Run isolated PostgreSQL/Redis tests and update this file before each milestone commit.
Preserve the release candidate branch.
