# Operations runbook

For local customer mode, follow [PowerShell startup and keyring recovery](byok-real.md). For production, follow the [deployment sequence](production-deployment.md). Check `/healthz` for a running process and `/readyz` for dependency status. During a planned stop, remove the API from proxy service, let streams drain, then stop the dashboard and API before stopping the backing stores. Keep normal data volumes. Run `docker compose ps` and inspect sanitized service logs for each dependency.

| Symptom | Diagnose and recover |
| --- | --- |
| Elevated latency | Compare request latency, first-token latency, upstream duration, retries and fallback. Inspect admission Redis timeouts, PostgreSQL pool wait, queue depth, and rollup job duration. Break down by deployment before changing capacity. |
| Admission Redis outage | Restore the configured instance and check `/readyz`. Production Compose fails closed for requests requiring unavailable Redis admission. Other environments may skip enforcement when configured fail-open. Verify reservations, durable usage and reconciliation before treating utilization as authoritative. |
| Cache Redis outage | Expect a provider path when exact cache is unavailable. Once recovered, use a mock or known-safe request to check that a fresh entry is stored and reused. Older generation namespaces remain unreachable after propagation. |
| PostgreSQL loss | Restore PostgreSQL connectivity and validate schema and readiness. Uncached authentication and persistence require the database. Usage writes that exhausted best-effort handling may be permanently lost. Check usage-write failures and drops. |
| Open circuits | Find upstream status and attempt accounting by deployment. Allow the configured cooldown and half-open probes to recover the circuit. Circuit state and probe concurrency are worker-local. |
| Budget discrepancy | Compare request-time spend, reservations and pending settlement with durable usage. Inspect pending records before running the existing budget reconciliation endpoint. Avoid flushing Redis accounting keys. |
| Cache invalidation | Use the smallest matching generation scope for a barrier. Verify the generation change across workers after pub/sub or refresh. Exact request deletion may race an in-flight write. |
| Dashboard inaccessible | Verify backend readiness and the dashboard's internal `GATEWAY_URL`. Confirm HTTPS origin and cookie settings. Use a trusted operator connection for backend inspection. |

The default Redis rate hold TTL is 120 seconds. The budget reaper checks every 10 seconds and handles up to 1,000 expired reservations per budget namespace per pass. Allow additional passes if a backlog remains. During an outage, stale or unavailable accounting may be held until Redis returns and the reaper or a budget operation can run. A rebuild lease expires in 30 seconds if the original worker cannot release it. Reconcile through the admin API once Redis and PostgreSQL are healthy.

When Redis publications are missed, cache generation refresh and auth-cache expiry become the cross-worker propagation paths. The defaults are 5 seconds for generation refresh and 10 seconds for cached authentication. Cache serving requires a fresh generation snapshot. A revoked key may still be accepted on another worker until its cached auth expires. Retain the normal drain period for planned restarts. A forced stop can truncate streams and lose work queued for best-effort persistence. [Isolated fault observations](../backend/eval/reports/hardening/failure-matrix.json)

Use request-scope deletion for a best-effort purge of a single cached response. An in-flight response or queued write can repopulate the same exact key after deletion. Use tag generation when a stable tag covers every affected request, model generation for a changed model's responses, and tenant generation for tenant-wide policy or data changes. Use one of those generation scopes whenever the old response must stay unreachable to later requests. Confirm propagation on every serving instance and account for responses already in flight. The request-level deletion spans Redis and PostgreSQL. A request-level barrier would require coordinating the writers with the control endpoint across both stores.

## Backup and restore

Use the matching PostgreSQL major-version client. The following commands use the development Compose service for illustration and run the binary archive operations inside PostgreSQL's container. Apply the equivalent production Compose prefix when operating production. Keep archive contents off stdout and copy them to private storage. Restore first to a newly created isolated database. Do not use `--clean` on a live system. Validate migrations, tenant/key counts, request and attempt relationships, snapshots and rollup freshness before cutover. [PostgreSQL backup and restore](https://www.postgresql.org/docs/current/backup-dump.html)

```sh
docker compose exec -T postgres pg_dump -U gateway -Fc -f /tmp/gateway.dump gateway
docker compose cp postgres:/tmp/gateway.dump ./gateway.dump
docker compose exec -T postgres createdb -U gateway gateway_restore_verify
docker compose exec -T postgres pg_restore --exit-on-error -U gateway -d gateway_restore_verify /tmp/gateway.dump
docker compose exec -T postgres psql -U gateway -d gateway_restore_verify -c 'select version_num from alembic_version'
```

For rollback, drain traffic and restore the last reviewed image and model registry. Verify schema compatibility against the previous application before reconnecting it. If a migration cannot be reversed without losing changes, restore to a separate database and reconcile post-backup writes before switching traffic. Roll back through a tested migration downgrade only after checking its specific data-loss behavior.

## Isolated qualification

Run the bounded mock probe from the repository root in Bash or PowerShell. The probe creates an independent Compose project and temporary settings. It destroys its own synthetic volumes after the run. Keep any existing production or developer databases outside this workflow.

```sh
uv run --directory backend --frozen python -m scripts.qualify_hardening --output eval/reports/hardening/compose-probe.json
```
