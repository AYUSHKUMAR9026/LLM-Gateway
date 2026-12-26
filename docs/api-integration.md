# Customer API integration

Use the base URL shown on the Integration page (configured through
`GATEWAY_PUBLIC_URL`), with the `/v1` suffix. Supply your generated gateway
API key as an Authorization bearer credential.

## Customer authentication

- `POST /auth/customer/register`, `/login`, `/logout`
- `GET /auth/customer/me`, `/sessions`
- `POST /auth/customer/verify-email`, `/resend-verification`, `/forgot-password`, `/reset-password`, `/change-password`, `/deletion-request`
- `PATCH /auth/customer/profile`
- `DELETE /auth/customer/sessions/{session_id}`

Authenticated customer endpoints use customer sessions. Browser mutations
require an approved Origin and dashboard CSRF token.

## Customer workspace

- `GET/POST /customer/providers`
- `PATCH/DELETE /customer/providers/{connection_id}`
- `POST /customer/providers/{connection_id}/verify`
- `GET /customer/models`, `GET/PUT /customer/settings`
- `GET /customer/budget`
- `GET/POST /customer/keys`, `POST /customer/keys/{key_id}/revoke`
- `GET /customer/overview`, `/savings`, `/timeseries`, `/distribution`, `/requests`, `/requests/{identity}`
- `POST /customer/playground`, `/cache/invalidate`

## Administrator

- `GET /admin/customers`
- `GET /admin/customers/summary`
- `PATCH /admin/customers/{customer_id}/status`
- `GET /admin/customers/{tenant_id}/providers`
- `GET/PUT /admin/customers/{tenant_id}/policy`
- `POST /admin/customers/{tenant_id}/providers/{connection_id}/disable`

Existing administrator and gateway APIs remain available. See the committed
[OpenAPI schema](openapi.json) for full contracts.

## Gateway examples

```bash
curl "$GATEWAY_BASE_URL/chat/completions" \
  -H "Authorization: Bearer $GATEWAY_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"gemini-flash","messages":[{"role":"user","content":"Hello"}]}'
```

```powershell
$body = @{ model = 'gemini-flash'; messages = @(@{role='user';content='Hello'}) } | ConvertTo-Json -Depth 5
Invoke-RestMethod "$env:GATEWAY_BASE_URL/chat/completions" -Method Post -Headers @{Authorization="Bearer $env:GATEWAY_API_KEY"} -ContentType 'application/json' -Body $body
```

Choose an enabled alias from `GET /v1/models`. Set `stream: true` for SSE
streaming and `model: auto` when automatic routing is enabled. Set the
`X-Gateway-Cache-Control: bypass` header to bypass caching. Inspect
`X-Gateway-Model`, `X-Gateway-Provider`, `X-Gateway-Deployment` and other
response headers for execution metadata. The dashboard includes Python and
JavaScript SDK examples.
