# Production-oriented Compose deployment

`compose.production.yml` is an independent single-host configuration. Its qualification scope is in the [Phase 12A report](../backend/eval/reports/hardening/qualification.md). Production deployment and high availability require separate verification.

Set these variables in a private Compose interpolation file and pass it explicitly with `--env-file`. Use absolute paths for the three files. Keep credentials outside the repository and protect them with host permissions.

| Variable | Value |
| --- | --- |
| `GATEWAY_RUNTIME_ENV` | Private gateway runtime env file containing `DATABASE_URL`, independent `ADMIN_TOKEN` and `KEY_HASH_SECRET` secrets, and only the provider credentials in use. |
| `GATEWAY_MODELS_FILE` | Reviewed model registry. Disable mock aliases for production and validate provider endpoints. |
| `PRODUCTION_POSTGRES_PASSWORD_FILE` | Private password file containing a generated password. Configure the matching credential in `DATABASE_URL`, with URL encoding where applicable. |
| `PRODUCTION_POSTGRES_USER`, `PRODUCTION_POSTGRES_DB` | Match these to `DATABASE_URL`. The service hostname is `postgres`. |
| `PRODUCTION_DASHBOARD_ORIGIN` | Exact HTTPS console origin when enabling the dashboard profile. |

The data network is internal. PostgreSQL, Redis, and the scrape listener have no host-published ports. API and optional dashboard ports bind to loopback. Terminate TLS in a host reverse proxy. Forward `/v1/` to the API and the console domain to the dashboard. Restrict `/admin/`, `/auth/admin/`, API schema and readiness routes at the public gateway proxy. Operator clients should use a private listener or tunnel. Disable proxy buffering for completion streams, preserve the public dashboard origin and configure idle timeouts above the stream timeout. The API ignores forwarded client address headers. Dashboard sign-ins therefore share the backend limit for the BFF's source address.

The production file runs one API worker with a 200-connection Uvicorn concurrency limit, 10 PostgreSQL pool connections plus 5 overflow, 100 HTTP connections per shared configured pool and 100 admission Redis connections. Background Redis and optional semantic resources have separate limits. Budget Redis persists AOF and uses no eviction. Cache Redis may evict and is ephemeral. With the default AOF `everysec` policy, a host crash can lose recent writes. The API stops accepting requests and gives in-flight requests up to 65 seconds before lifespan teardown, within the Compose 120-second stop grace. The production profile selects strict Redis availability for admission and keeps cache serving off until configured explicitly. Use the normal rollup worker at 60-second cadence and leave unqualified semantic and ML settings off.

Run these commands from the root in Bash or PowerShell. Take a database backup before upgrading an existing stack.

```sh
docker compose --env-file production.compose.env -f compose.production.yml up -d --wait postgres redis redis-cache
docker compose --env-file production.compose.env -f compose.production.yml run --rm migrate
docker compose --env-file production.compose.env -f compose.production.yml up -d --build --wait api
docker compose --env-file production.compose.env -f compose.production.yml exec api python -m app.cli create-admin --username operator
docker compose --env-file production.compose.env -f compose.production.yml --profile dashboard up -d --build --wait dashboard
docker compose --env-file production.compose.env -f compose.production.yml --profile observability up -d prometheus
```

Run migrations explicitly before serving traffic. The health check verifies dependency readiness and does not prove that the schema is current. Manage Prometheus access on a trusted network. Optional Grafana can consume that Prometheus instance using the provisioned dashboards in `observability/grafana`. The development Compose file publishes additional ports and uses development defaults. [Docker Compose secrets](https://docs.docker.com/compose/how-tos/use-secrets/)

Hard monthly budget admission compares existing spend plus outstanding reservations with the configured threshold. An admitted request may take the total above the threshold. In the two-gateway mock check, one request settled at `0.00001000` against a `0.00000500` threshold and the other received HTTP 429. Use this control as an admission threshold. A strict spend cap requires a separate control. Redis fail-closed configuration protects admission during an outage. [Two-gateway accounting evidence](../backend/eval/reports/hardening/closeout-accounting-probe.json)
## Self-service configuration

The [local Windows startup](byok-real.md) is intended for development. Production configuration requires deployment-specific secrets, origin and email settings.

Enable customer registration only after configuring HTTPS, SMTP with TLS,
the expected customer Origin and the server-only BYOK encryption keyring.
Configure `BYOK_ENABLED=true` and `BYOK_MOCK_ENABLED=false`. Set the dashboard's
`GATEWAY_PUBLIC_URL` to the externally reachable gateway base URL. Serve the
dashboard and gateway behind the intended TLS reverse proxy. Configure
platform provider/model allowlists and conservative rate ceilings.

Apply Alembic migrations on a backed-up database before deploying new code.
See [provider credential security](provider-credentials-security.md) for
keyring backup and rotation, and [Phase 13 progress](phase13-progress.md)
for release qualification.
