# Mock-backed product demo

## Self-service BYOK demo

Use a separate Compose project with `compose.byok-demo.yml`. The registry assigns
synthetic model prices and deterministic mock responses to Gemini, Groq and
OpenAI connection types. No provider services are contacted. Create a random
development-only encryption keyring and save it securely if you intend to reuse
the demo database.

**Bash**

```bash
export BYOK_ENCRYPTION_KEYS="$(python -c 'import secrets,base64,json; print(json.dumps({"1":base64.b64encode(secrets.token_bytes(32)).decode()}))')"
export API_PORT=8001 DASHBOARD_PORT=3101 POSTGRES_PORT=55434 REDIS_PORT=56383 CACHE_REDIS_PORT=56384
export DASHBOARD_ORIGIN=http://localhost:3101 GATEWAY_PUBLIC_URL=http://localhost:8001
export WITH_SEMANTIC=false
docker compose -p gateway-byok-demo --env-file .env.demo -f docker-compose.yml -f compose.byok-demo.yml up -d --wait postgres redis redis-cache
docker compose -p gateway-byok-demo --env-file .env.demo -f docker-compose.yml -f compose.byok-demo.yml --profile dashboard build api dashboard
docker compose -p gateway-byok-demo --env-file .env.demo -f docker-compose.yml -f compose.byok-demo.yml run --rm -T --no-deps api alembic upgrade head
docker compose -p gateway-byok-demo --env-file .env.demo -f docker-compose.yml -f compose.byok-demo.yml --profile dashboard up -d --wait api dashboard
```

**PowerShell**

```powershell
$env:BYOK_ENCRYPTION_KEYS = python -c 'import secrets,base64,json; print(json.dumps({"1":base64.b64encode(secrets.token_bytes(32)).decode()}))'
$env:API_PORT='8001'; $env:DASHBOARD_PORT='3101'; $env:POSTGRES_PORT='55434'
$env:REDIS_PORT='56383'; $env:CACHE_REDIS_PORT='56384'
$env:DASHBOARD_ORIGIN='http://localhost:3101'; $env:GATEWAY_PUBLIC_URL='http://localhost:8001'
$env:WITH_SEMANTIC='false'
$demo = @('compose','-p','gateway-byok-demo','--env-file','.env.demo','-f','docker-compose.yml','-f','compose.byok-demo.yml')
docker @demo up -d --wait postgres redis redis-cache
docker @demo --profile dashboard build api dashboard
docker @demo run --rm -T --no-deps api alembic upgrade head
docker @demo --profile dashboard up -d --wait api dashboard
```

Open [the customer website](http://localhost:3101/welcome), register a new
account, then inspect the development-only mail folder:

```bash
docker compose -p gateway-byok-demo --env-file .env.demo -f docker-compose.yml -f compose.byok-demo.yml exec api ls /tmp/byok-email
```

```powershell
docker @demo exec api ls /tmp/byok-email
```

Read the appropriate `.eml` file with the same Compose command followed by
`exec api cat /tmp/byok-email/<filename>.eml`. Paste the single-use token into
the verification form and sign in. In Provider connections, add Gemini,
Groq and OpenAI using distinct dummy strings of at least 12 characters. Test
each connection and confirm the `mock_verified` status. Enable the
`demo-gemini`, `demo-groq`, `demo-openai` and `demo-fallback` aliases.
Generate a gateway key and use the playground or the integration examples
with these aliases. Exact mode supports repeated non-streaming requests.
Enable rule routing and cascading, send `6 * 7` with automatic routing to
exercise the scripted responses, and explicitly request `demo-fallback`
to exercise mock retry/fallback. Visit Usage and Requests.

For administration, create an administrator using the same Compose project
and the existing `python -m app.cli create-admin --username administrator`
command. Open `/login` and then Customers. The original mock demo remains
available with its existing Compose override.

This walkthrough uses a fresh Compose project and deterministic mock providers. It makes no OpenAI, Gemini, Groq or judge calls and needs no provider keys. The checked-in `.env.demo` selects itself as the service environment file and contains no provider credentials. The demo override mounts `examples/models.mock-demo.yaml`, a three-tier mock registry with scripted bad and good answers, a failing alias with fallback, and synthetic prices. These prices and dashboard savings do not describe provider billing or actual money saved.

## Start a fresh demo stack

From the repository root, start a separate project so existing development and validation volumes stay separate.

**Bash**

```bash
bash scripts/quickstart.sh
bash scripts/smoke-demo.sh
docker compose -p gateway-demo --env-file .env.demo -f docker-compose.yml -f compose.demo.yml exec api python -m app.cli create-admin --username administrator
```

**PowerShell**

```powershell
$env:WITH_SEMANTIC = 'false'
$demo = @('compose', '-p', 'gateway-demo', '--env-file', '.env.demo', '-f', 'docker-compose.yml', '-f', 'compose.demo.yml')
docker @demo up -d --wait postgres redis redis-cache
docker @demo --profile dashboard build api dashboard
docker @demo run --rm -T --no-deps api alembic upgrade head
docker @demo --profile dashboard up -d --wait api dashboard
docker @demo exec api python -m app.cli create-admin --username administrator
```

The CLI prompts for the admin password. Sign in at [http://localhost:3100](http://localhost:3100). Select **Tenants**, create a tenant, open its **API Keys** page, create a key and store the one-time value in a shell variable.

```bash
export GATEWAY_TENANT_KEY='paste-the-one-time-key-here'
```

```powershell
$env:GATEWAY_TENANT_KEY = 'paste-the-one-time-key-here'
```

Send a completion:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_TENANT_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"model":"mock-echo","temperature":0.1,"messages":[{"role":"user","content":"Say hello."}]}'
```

```powershell
$request = @{model='mock-echo'; temperature=0.1; messages=@(@{role='user'; content='Say hello.'})} | ConvertTo-Json -Depth 5
Invoke-RestMethod http://localhost:8000/v1/chat/completions -Method Post `
  -Headers @{Authorization="Bearer $env:GATEWAY_TENANT_KEY"} -ContentType 'application/json' -Body $request
```

## Walkthrough

1. **Administrator login and tenant:** sign into the console and create a named tenant.
2. **API key:** open the tenant's API Keys section, create a key, copy it once, and verify the console no longer displays the raw value.
3. **Chat:** send the `mock-echo` request above. The mock response echoes the user text and reports synthetic token usage.
4. **Exact cache:** in tenant Cache settings choose `exact`, save, send the same request twice, and open Requests. The later eligible request should show an exact hit. `mock-echo` has zero configured price, so this hit does not demonstrate monetary savings.
5. **Automatic routing:** turn Routing `on`, select the `rules` engine and balanced policy. Set Cache to `off` for the routing and cascade examples. Send `model: auto` with the user content exactly `6 * 7`. Inspect the route header and request row for the selected tier. Routing is tenant controlled.
6. **Provider fallback:** call `demo-fallback` and inspect Attempts. Its mock primary returns unavailable and the configured fallback alias is `demo-small`.
7. **Quality escalation:** enable cascade with two maximum escalations, then send `model: auto` with user content exactly `6 * 7`. The mock small and medium tiers return `0`; the powerful tier returns `42`. Inspect cascade response headers and request detail for the escalation steps. These scripted outputs demonstrate the evaluator path, not general model quality.
8. **Rate-limit rejection:** set Requests per minute to 1 in Limits and Budget, make two cache-disabled calls within one minute, observe HTTP 429 on the rejected request, and restore the limit.
9. **Budget enforcement:** restore rate capacity and set a low hard budget. The demo registry uses synthetic prices. Admission compares spend and active reservations with the threshold; an admitted request can overshoot at settlement, then a later request is rejected. Do not interpret the displayed amount as a provider charge.
10. **Cache invalidation:** switch Cache back to `exact`, issue a cacheable request twice, then use the Cache page's generation invalidation and issue it again. The invalidation audit appears in Audit. A generation bump supplies the cross-worker barrier.
11. **Request and attempt history:** open Requests, filter to a demo alias, and inspect request detail for provider attempts, routing and cascade fields.
12. **Savings analytics:** run the existing idempotent seed command to populate clearly labeled synthetic history. It creates a flagged tenant, a revoked sample key and 64 content-free records, and makes no provider calls:

    ```bash
    docker compose -p gateway-demo --env-file .env.demo -f docker-compose.yml -f compose.demo.yml exec api python -m app.cli demo-data --slug demo-dashboard
    ```

    ```powershell
    docker compose -p gateway-demo --env-file .env.demo -f docker-compose.yml -f compose.demo.yml exec api python -m app.cli demo-data --slug demo-dashboard
    ```

    Open Overview and Insights. The seeded savings are synthetic and are not real billing savings.
13. **Audit and account:** visit Audit for admin actions, then Account for active sessions and password/session controls.
14. **System and monitoring:** open System for health, routing flags and rollup freshness. Start the observability profile for Prometheus and Grafana:

    ```bash
    export GRAFANA_ADMIN_PASSWORD="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
    docker compose -p gateway-demo --env-file .env.demo -f docker-compose.yml -f compose.demo.yml --profile observability up -d --wait prometheus grafana
    ```

    ```powershell
    $env:GRAFANA_ADMIN_PASSWORD = python -c 'import secrets; print(secrets.token_urlsafe(32))'
    docker compose -p gateway-demo --env-file .env.demo -f docker-compose.yml -f compose.demo.yml --profile observability up -d --wait prometheus grafana
    ```

    Prometheus is at `http://localhost:9090`; Grafana is at `http://localhost:3000` with username `admin` and the generated password. Keep these demo ports private.

## Screenshots and UI checks

The dashboard guide includes [screenshots](dashboard.md#screenshots). Compose-backed Playwright checks cover login/logout, tenant creation, one-time key handling and revocation, limits and budgets, cache settings and invalidation, quality settings, deployment overrides, audit, account/session actions, request details and selected accessibility checks. Provider credential editing and optional judge behavior are not represented as dashboard features.

## Stop the demo

```bash
docker compose -p gateway-demo --env-file .env.demo -f docker-compose.yml -f compose.demo.yml --profile dashboard --profile observability down
```

```powershell
docker compose -p gateway-demo --env-file .env.demo -f docker-compose.yml -f compose.demo.yml --profile dashboard --profile observability down
```

This stops the named demo project without removing volumes. To remove only the demo project's volumes after confirming the project name, add `--volumes`.
