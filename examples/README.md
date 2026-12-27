# OpenAI Python client examples

Start the isolated [operator mock quickstart](../docs/demo-guide.md). For the customer BYOK stack on port 8001, see the [customer integration examples](../docs/api-integration.md). The Docker wrapper runs each example with the locked Python SDK and passes the local operator token internally. It prints assertions and outcomes. Mutating examples create a disposable demo tenant and revoke its key on exit.

| Command | Demonstration |
| --- | --- |
| `bash scripts/smoke-demo.sh basic` | Mock chat completion. |
| `bash scripts/smoke-demo.sh streaming` | Assemble an SSE stream from SDK chunks. |
| `bash scripts/smoke-demo.sh cache` | Observe an exact miss followed by a hit. |
| `bash scripts/smoke-demo.sh invalidate` | Bump the tenant generation and observe a cache miss. |
| `bash scripts/smoke-demo.sh routing` | Exercise tier selection, provider fallback and quality escalation with scripted responses. |
| `bash scripts/smoke-demo.sh admin` | Fetch admin system status using the SDK's generic GET method. |
| `bash scripts/smoke-demo.sh` | Run the combined smoke including health endpoints. |

For a host Python environment, run `uv run --directory backend --frozen python ../examples/mock_demo.py <action>`. The default API base is `http://localhost:8000`. Use `GATEWAY_URL` to change it. Supply a disposable `GATEWAY_TENANT_KEY` for basic or streaming use, or a local `GATEWAY_ADMIN_TOKEN` for provisioning and admin calls. The original [minimal chat and streaming example](openai_client_demo.py) accepts `GATEWAY_BASE_URL` including `/v1`.

For the local BYOK customer gateway, set `GATEWAY_BASE_URL=http://localhost:8001/v1`, `GATEWAY_TENANT_KEY` to your customer-issued gateway key, and `GATEWAY_MODEL` to an enabled alias (or `auto` if routing is enabled). Run the same example against the mock-backed BYOK demo to avoid billable inference.
