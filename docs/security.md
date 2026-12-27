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

The API uses Debian Trixie slim and the dashboard uses Alpine 3.25. The Dockerfiles pin the base image indexes and apply signed distribution updates. Python and Node dependencies come from the committed lockfiles. Promote the tested runtime image digests. A rebuild can pick up newer system package versions.

| Image | Bookworm critical / high | Selected base critical / high |
| --- | ---: | ---: |
| API | 2 / 77 | 0 / 51 on Debian 13.8 |
| Dashboard | 1 / 9 | 0 / 0 reported on Alpine 3.25.1 |

Trivy 0.77.0 used the same December 22, 2026 advisory database for all four images. The historical database had counted 71 high findings on the Bookworm API. The latest database listed no fixed package version for the 51 remaining high Trixie findings. Alpine 3.25 is upstream-supported. Trivy warned that its EOL catalogue lacked a 3.25 entry. Zero findings describe this scanner run. [Full package and CVE inventory](../backend/eval/reports/hardening/closeout-image-scan.json) [Historical image audit](../backend/eval/reports/hardening/image-audit.json) [Alpine release support](https://alpinelinux.org/releases/) [Alpine security feed](https://secdb.alpinelinux.org/v3.25/)

| Package group | Runtime role and exposure assessment |
| --- | --- |
| Bookworm `libgssapi-krb5-2`, `libk5crypto3`, `libkrb5-3`, `libkrb5support0` | These contributed 60 high findings in the fresh baseline. They are absent from the selected Trixie API image. The gateway uses asyncpg password authentication in the supplied Compose deployment. |
| `libsqlite3-0` | It supports Python's optional SQLite interface. Gateway request SQL uses PostgreSQL and has no direct SQLite path. The Bookworm critical `CVE-2025-7458` is fixed in Trixie. Six other high SQLite findings remain in the Trixie scan. [Debian SQLite advisory](https://security-tracker.debian.org/tracker/CVE-2025-7458) |
| Bookworm `zlib1g` and `gzip` | Compression libraries can be used by runtime code. The critical `CVE-2023-45853` finding concerns MiniZip. Trixie reports the zlib issue fixed. The gateway and dashboard do not expose a MiniZip or system gzip command through their HTTP routes. [Debian zlib advisory](https://security-tracker.debian.org/tracker/CVE-2023-45853) |
| `bsdutils`, `dpkg`, `login`, `mount`, `util-linux`, `perl-base`, `ncurses-base`, `ncurses-bin` | Image administration, login, mounting, scripting and terminal tooling. HTTP request handling does not invoke these executables. These packages are retained as base-image components. |
| `libacl1`, `libblkid1`, `liblastlog2-2`, `libmount1`, `libsmartcols1`, `libncursesw6`, `libtinfo6`, `libsystemd0`, `libudev1`, `libuuid1` | Base-system and shared libraries. Some are dependencies of the listed tools or optional Python modules. There is no demonstrated application entry point to their flagged paths. Removing libraries without validating their dependency closure could break supported operators or runtime paths. |

The API leaves `uv` out of the image and removes `pip`. The dashboard removes `npm` and `npx`. Keep both services non-root and the databases, Redis and scrape listener off published ports. Use a private container network and restrict host and administrative access. Test a read-only root filesystem with required writable mounts before enforcing it. Production security certification requires updated scans, residual review, and controls verified on the actual deployment. [Release readiness](../backend/eval/reports/hardening/release-readiness.md)

The closeout reran PyPI audits on runtime, development and evaluation locks and npm audits with and without development dependencies. Those audits reported zero findings. PyPI does not index the `+cpu` wheel, so the upstream PyTorch version was audited separately. The optional semantic lock moved from 2.10.0 to 2.13.0 after the upstream audit reported `PYSEC-2026-139` and `PYSEC-2025-194`. The upstream 2.13.0 audit reported zero findings. Keep semantic serving off in the release profile. [PyTorch loading advisory](https://osv.dev/vulnerability/PYSEC-2026-139) [PyTorch JIT advisory](https://osv.dev/vulnerability/PYSEC-2025-194)
## Self-service credential boundary

Local BYOK mode keeps the encryption keyring outside the repository and preserves it across startup. See [keyring recovery](byok-real.md).

Customer authentication, provider credential encryption and application gateway
keys use distinct credential types. See
[provider credential security](provider-credentials-security.md) and
[administrator guide](administrator-guide.md) for key custody, suspension
and revocation behavior.
