# Gateway security

| Boundary | Control |
| --- | --- |
| `GET /healthz`, `GET /readyz` | Liveness and dependency status. Keep readiness on the operator network or allow only the reverse proxy and health monitor. |
| `GET /v1/models`, `POST /v1/chat/completions` | Tenant bearer key, active tenant and model authorization. Keep fallback, cache and judge policies scoped to the authenticated tenant. |
| `/v1/cache/invalidate` | Tenant-authenticated scopes, bounded tags and an invalidation rate limit. Use a generation bump when a barrier is necessary. |
| `/admin/*` | Static operator bearer token or a valid administrator session bearer token. The backend does not read dashboard cookies. |
| `/auth/admin/*` | Login throttling and hashed session tokens. Logout revokes the current session. A password change revokes the account's sessions. |
| Dashboard browser routes | HttpOnly session cookie, Secure in HTTPS deployments, SameSite, CSP and origin/CSRF validation for browser mutations. Direct bearer clients must secure their own credentials. |
| Metrics | Separate unpublished listener in production Compose. Use a separate trusted scrape network for remote collection. Route mode requires a production token. |

Local admin changes evict authentication entries immediately. Other workers use Redis invalidation and the configured auth-cache TTL as the fallback. A request admitted before a change may complete. Key expiry is checked against the key's expiry even when authentication context is cached. Avoid forwarding authorization headers to logs, analytics, traces or browser telemetry. Return raw gateway keys only at creation, and retain their hashes and prefixes in storage.

The server generates `X-Gateway-Request-ID` for accounting and persistence. Use one `X-Request-ID` for client correlation. Reusing a correlation value does not provide API idempotency. Send JSON and use a reverse proxy request-size cap aligned with `MAX_BODY_BYTES`. Model and provider base URLs come from trusted operator configuration. Treat changes to registry files and environment overrides as privileged deployments.

Generate independent high-entropy gateway secrets using the system CSPRNG. Production rejects short, reused or low-diversity gateway secrets and the development database credential. Use private access-controlled runtime files, secure backups and TLS on untrusted network segments. Production rejects request-body logging and demo seed commands. Rotating `KEY_HASH_SECRET` requires a plan to issue replacement tenant keys. [OWASP Secrets Management](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet)

Run package audits from the repository root in Bash or PowerShell.

```sh
uv export --directory backend --frozen --no-dev --no-emit-project --no-hashes --output-file python-runtime-audit.txt
uvx pip-audit --disable-pip --no-deps -r python-runtime-audit.txt
npm --prefix dashboard audit --omit=dev
npm --prefix dashboard audit
```

See the [Phase 12A report](../backend/eval/reports/hardening/qualification.md) for the scope and result of package and image checks.

The runtime builds apply Debian Bookworm package updates from the signed repositories. Application language dependencies still come from the committed lockfiles. For a repeatable deployment, promote the tested image digest. Rebuilding against newer Debian repository snapshots can change system package versions.

The rescanned API image has 2 critical and 71 high Debian package findings. The dashboard image has 1 critical and 9 high Debian package findings. The feed supplied no fixed package version for any remaining result. Four Kerberos libraries account for 56 high API findings. The provided PostgreSQL configuration uses password authentication. Additional flagged system components include Debian package/archive tooling, terminal libraries, and system libraries. The non-root runtime does not use login or package-management tooling in normal HTTP requests. Python, Rust and Node package-manager findings were removed from the runtime scan by leaving package managers out of the final filesystem. The [image audit](../backend/eval/reports/hardening/image-audit.json) lists the exact package versions and severity per finding.

The image scan flags `CVE-2023-45853` against `zlib1g`. Debian builds Bookworm zlib without the affected MiniZip component. `CVE-2025-7458` remains reported for the API's Bookworm SQLite library. Request-facing SQL uses PostgreSQL. Keep the deployment non-root, restrict host and administrative access, and review advisories whenever the base images change. [Debian MiniZip advisory](https://security-tracker.debian.org/tracker/CVE-2023-45853) [Debian SQLite advisory](https://security-tracker.debian.org/tracker/CVE-2025-7458)
