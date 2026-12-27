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

Set `GATEWAY_API_KEY` privately in the process environment using your generated gateway key. For the local BYOK stack the base URL is `http://localhost:8001/v1`. Enable automatic routing before using `auto`, or substitute an enabled alias returned by `GET /v1/models` (for example `groq-gpt-oss-20b` in real mode or `demo-gemini` in mock mode).

### Python

Install with `python -m pip install openai`.

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url=os.getenv("GATEWAY_BASE_URL", "http://localhost:8001/v1"),
    api_key=os.environ["GATEWAY_API_KEY"],
)
result = client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "Hello"}],
)
print(result.choices[0].message.content)
```

### JavaScript

Install with `npm install openai`. Run the example as an ES module.

```javascript
import OpenAI from "openai";

const client = new OpenAI({
  baseURL: process.env.GATEWAY_BASE_URL ?? "http://localhost:8001/v1",
  apiKey: process.env.GATEWAY_API_KEY,
});
const result = await client.chat.completions.create({
  model: "auto",
  messages: [{ role: "user", content: "Hello" }],
});
console.log(result.choices[0].message.content);
```

### curl

```bash
curl http://localhost:8001/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"auto","messages":[{"role":"user","content":"Hello"}]}'
```

### PowerShell

```powershell
$body = @{ model = 'auto'; messages = @(@{role='user';content='Hello'}) } | ConvertTo-Json -Depth 5
Invoke-RestMethod 'http://localhost:8001/v1/chat/completions' -Method Post -Headers @{Authorization="Bearer $env:GATEWAY_API_KEY"} -ContentType 'application/json' -Body $body
```

### Streaming

Use the same client as above with `stream=True` in Python:

```python
with client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "Hello"}],
    stream=True,
) as stream:
    for chunk in stream:
        if chunk.choices:
            print(chunk.choices[0].delta.content or "", end="", flush=True)
```

Raw REST clients can set `"stream": true` and consume server-sent events. For cache bypass use `X-Gateway-Cache-Control: bypass`. Inspect `X-Gateway-Model`, `X-Gateway-Provider`, `X-Gateway-Deployment` and request details for execution metadata. Real-mode generation can incur provider charges; use demo mode for integration smoke tests.