# Local real-provider BYOK

From the repository root in PowerShell, use:

```powershell
.\scripts\start-real.ps1
.\scripts\start-demo.ps1
```

Both commands switch the existing `gateway-byok-demo` Compose project between
the two configurations. Only one mode runs at a time. They retain the
PostgreSQL and Redis volumes, existing customers, gateway keys, provider
credentials and history. PostgreSQL uses host port 15432; the API uses 8001,
the dashboard 3101, and Redis uses 16379/16380. The scripts run
`alembic upgrade head` before starting the API. Existing images are reused and missing application images are built automatically.

The scripts recover the existing API's encryption keyring and save it under
`%LOCALAPPDATA%\LLM-Gateway\gateway-byok-demo-keyring.json`. Keep this file
private and back it up securely. If the original API container is missing and
the existing database has no saved keyring, supply the original
`BYOK_ENCRYPTION_KEYS` (and `BYOK_KEY_VERSION` if applicable) in the current
PowerShell session. The scripts refuse to generate a replacement for an
existing database.

To rebuild the affected API and dashboard images after updating the repository, run:

```powershell
.\scripts\start-real.ps1 -UpdateApi -UpdateDashboard
```

Subsequent switches use the ordinary commands. The optional build switches rebuild only the named application services.
If PowerShell blocks script execution, use
`powershell -NoProfile -ExecutionPolicy Bypass -File scripts/start-real.ps1`.

## Manually test Gemini

1. Start real mode and visit <http://localhost:3101/welcome>. Sign in with
   your existing customer account. For a new account, register there, then read
   the verification email locally:

   ```powershell
   docker exec gateway-byok-demo-api-1 ls -t /tmp/byok-email
   $mail = 'replace-with-the-filename.eml'
   docker exec gateway-byok-demo-api-1 cat "/tmp/byok-email/$mail"
   ```

   Replace `<filename>` with the appropriate file name, paste the single-use
   token into the verification form, and sign in.

2. Open **Provider connections**. Use the Gemini connection you already saved
   or add your own Gemini API key. Click **Test connection**. This requests
   the provider's model list using the saved key. It does not generate text.
   The status must be `verified`, with an available registry model.
   A connection previously marked `mock_verified` requires this manual test
   in real mode. If it fails, check the displayed verification error and
   replace the key if needed.

3. Open **Models & optimization**. Enable `gemini-3.8-flash` (upstream
   `gemini-3.8-flash`), set it as the default playground model, set routing,
   quality cascade, and cache mode to `off`, and click **Save settings**.
   Uncheck **Use eligible registry fallbacks** and clear any fallback model
   selections. If the model is missing, the
   provider's model list did not advertise the configured upstream model.
   Check model access in your Gemini account.

4. Open <http://localhost:3101/dashboard/playground>. Select
   `gemini-3.8-flash`, enter `What is 2 + 2? Answer with only the number.`,
   set temperature to 0 and maximum tokens to 256, and uncheck streaming
   for the initial test. Tick **I understand this may incur provider
   charges** and click **Generate**. This is the manual inference call
   and may consume your provider quota or incur charges.

5. Expect a provider-generated answer of 4. Open **View accounted usage
   and request details**. Confirm the selected model is `gemini-3.8-flash`,
   the provider is Gemini, the connection name is yours, and the request
   succeeded. Provider errors appear as errors; the real configuration
   disables mock execution and has no real-model mock fallback.

Groq and OpenAI work the same way. Save and manually test your own keys,
then enable the corresponding registry aliases `groq-gpt-oss-120b` (Groq)
and `gpt-4o-mini` (OpenAI). Model access depends on the provider account.

Switching back to demo mode requires testing the connection again (demo
verification uses mock model discovery) and selecting demo aliases in
Models & optimization. Switching modes changes neither stored provider
keys nor accounts. Existing demo request history remains in the same
workspace, including synthetic costs and results.

Startup, migrations and readiness checks do not send provider inference
requests. No global provider API keys are configured by either override.

## Model eligibility and real-mode troubleshooting

The real override loads `examples/models.byok-real.yaml` in both the API and
administrator dashboard. The registry and platform allowlist are configured once
for all customers. The customer must test the connection, select the eligible
models, and save workspace settings. A demo selection is shown as unavailable;
saving the new selection reconciles it without relaxing any administrator policy.
The provider test checks the authenticated model list and persists the intersection
with the registry. The database is read afresh for customer model lists and BYOK
requests, and connection revisions scope cached responses. Retest after replacing
a key or updating the registry. A disabled or platform-blocked connection is
excluded immediately. `mock_verified` credentials must be tested in real mode.

Groq retired Llama 3.3 70B on free/developer tiers in August 2026, so the real
registry includes `groq-gpt-oss-120b` (`openai/gpt-oss-120b`). Llama remains
available only where the account advertises it. Gemini 2.5 Flash was superseded;
use `gemini-3.8-flash` for current accounts. See [Groq deprecations](https://console.groq.com/docs/deprecations),
[Groq model card](https://console.groq.com/docs/model/openai%2Fgpt-oss-120b),
[Gemini models](https://aistudio.google.com/docs/models), and [Gemini pricing](https://aistudio.google.com/docs/pricing).
Prices are configured estimates and should be reviewed as provider rates change.

## Browser autofill

Provider credential fields start empty, use provider-specific input identifiers,
are outside login forms, and use `autocomplete="new-password"` for masked API
keys. The dashboard checks for unexpected DOM changes and obvious login-password
formats before submission. Successful saves and replacements clear the fields.
Saved credentials are represented only by their masked suffix. Browser password
managers and extensions can ignore autocomplete and extension hints, may offer
password-generation or autofill suggestions, and can fill values while dispatching
ordinary input events. Browsers provide no reliable way to disable all such actions.
If suggestions persist, dismiss them or disable autofill for this site in the
browser/password manager. Verify manually with your normal Chrome and Edge profile
if you use saved credentials or a third-party extension.

The automated browser check uses fresh Chrome/Edge contexts and simulates both
silent DOM autofill and input events. It does not import private browser profiles.

## Real-provider runtime troubleshooting

Automatic routing selects from the workspace's explicitly enabled eligible
models. A verified connection alone does not create a fallback. Fallbacks must
also be enabled in the registry and permitted by the workspace; there are no
implicit cross-provider or mock fallbacks in real mode.

Explicit real-provider streaming allows up to 45 seconds for the initial chunk, within
the gateway's 60-second total request deadline. Gemini 3.8 Flash is a reasoning
model and may take longer before emitting its first chunk. The previous 10-second
limit caused repeated cancellations even when the connection was verified.
A first-chunk timeout on a real BYOK deployment is not retried against that same
deployment during the request. Other eligible fallback deployments can still be
tried within the remaining deadline. When the circuit is cooling down, the gateway
returns a cooldown error until a new probe is permitted by the circuit breaker.

If generation fails, the Playground displays the provider error category and the
request metadata, including any recorded upstream HTTP status and the request ID.
The execution attempt records use `http_status: null` when there was no captured
upstream HTTP response. Older records may contain a synthesized HTTP status.
The API log event `provider_attempt_failed` includes the provider, upstream model,
deployment, attempt number, actual HTTP status when known, duration, and a fixed
sanitized message. Provider error bodies, prompts and credentials are excluded.

For cache diagnostics, use Single request mode and a sufficient token budget. See [the exact cache investigation and reproducible demonstration](byok-cache.md). For runtime diagnosis, temporarily use explicit model selection and cache mode
`off`. Start with a short prompt and a token budget of 1024 (reasoning models may
use part of the budget internally). Test once with **Stream response** unchecked,
then once with it checked. Repeat with Automatic routing and inspect the request's
selected provider/model and attempts. For Groq, first retest the connection and
enable `groq-gpt-oss-120b` if discovery advertises it. A quota or billing failure
requires resolving the provider account's limit; a provider outage requires
waiting for service recovery. Manual generation may incur provider costs.

### Provider overload and fallback configuration

A recorded upstream HTTP 503 means the gateway received that status from the
provider endpoint. The `provider_attempt_failed` event now captures a recognized
provider error code, a fixed sanitized summary, the parsed upstream Retry-After
value, and the backoff before each attempt. Raw error bodies are never logged.
Error bodies on streamed HTTP failures are read only up to 16 KiB and for at
most one second; the original status is preserved even if those diagnostics
are missing or incomplete.

Real mode uses a one-second exponential retry base with bounded jitter (up to
an eight-second backoff), the configured attempt limit, and the existing total
request deadline. A provider Retry-After that exceeds the remaining deadline or
configured retry-wait ceiling causes the gateway to skip retrying that deployment
within the request. Eligible fallback deployments may still be tried. The real
registry explicitly permits Gemini 3.8 Flash to fall back to Groq GPT-OSS 120B.
The customer must retest a stale Groq connection, enable `groq-gpt-oss-120b`, and
permit it in the fallback settings (or use eligible registry fallbacks). A saved
connection by itself does not authorize inference or additional provider charges.

The Playground offers automatic, provider-default, low, medium and high reasoning effort. Automatic requests with a healthy compatible fallback use shorter complexity-dependent attempt budgets. See [adaptive routing](phase15-routing.md).
Only the configured compatible Gemini 3.8 Flash and Groq GPT-OSS adapters forward
this parameter. Explicit reasoning levels have separate cache identities.
Default reasoning remains unchanged unless the customer selects a level.
See [Gemini thinking](https://aistudio.google.com/docs/thinking), [Gemini OpenAI compatibility](https://aistudio.google.com/docs/openai), and [Groq reasoning](https://console.groq.com/docs/reasoning).
