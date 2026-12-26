# Provider credential security

`BYOK_ENCRYPTION_KEYS` is a JSON map from numeric key version to standard
base64-encoded 32-byte AES key. `BYOK_KEY_VERSION` selects the current version.
The setting must originate in secure server configuration. Never commit it,
include it in customer-facing environment variables, or derive it from account
passwords or gateway key hashing secrets.

```mermaid
sequenceDiagram
  Customer->>Backend: Submit credential over HTTPS
  Backend->>Backend: Generate 96-bit random nonce
  Backend->>Backend: AES-256-GCM with tenant, connection, provider and version AAD
  Backend->>PostgreSQL: Ciphertext, nonce, key version and mask
  Backend-->>Customer: Masked connection metadata
  Executor->>PostgreSQL: Fetch current authorized connection
  Executor->>Backend: Authenticate and decrypt ciphertext
  Executor->>Provider: Authorized request
```

Authentication fails if ciphertext is substituted across tenants, connections,
provider types or versions. Wrong keys and invalid ciphertext fail closed.
Authorization headers are request-local and provider base URLs are configured
server-side. Verification requests model lists with bounded timeouts and
sanitized errors. Mock verification is explicitly identified and is disabled
in production.

## Backup and rotation

Back up the database and the encryption keyring separately, using restricted,
encrypted storage. The keyring is required to recover provider connection
credentials. Losing all copies of an old key requires those customers to
replace their provider keys.

To rotate the master key, install a new random 32-byte key under a new numeric
version while retaining old versions. Select the new version and deploy the
keyring consistently to all workers. New and replaced connections use the
current key. Existing records remain decryptable with their original version.
Re-encrypt existing records before retiring old keys. With the new keyring
installed consistently, run the command from the backend directory (Bash or
PowerShell):

```bash
uv run --frozen python -m app.cli rotate-provider-credentials
```

For a Compose deployment, run `docker compose exec api python -m app.cli
rotate-provider-credentials` with the same configuration. The command locks
old-version rows, re-encrypts them in one transaction, and increments connection
revisions. A decryption error rolls back the transaction. Re-run until the
reported count is zero, and retain old keys for backups that still require them.

The service process and infrastructure operators with access to both the database
and master key are trusted. Application APIs and dashboard pages expose only
masked metadata. Protect memory, crash dumps, deployment secrets, backups and
development email directories with host-level access restrictions. Python
immutable strings cannot guarantee deterministic memory zeroization.
