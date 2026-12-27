import { CopyCode } from "@/components/copy-code";

import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function Integration() {
  const client = await customerGateway();
  const [models, settings] = await Promise.all([
    customerData(client.GET("/customer/models")), customerData(client.GET("/customer/settings")),
  ]);
  const model = settings.routing_mode === "on" && models.some(model => model.enabled)
    ? "auto" : models.find(model => model.enabled)?.name ?? "YOUR_ENABLED_MODEL";
  const url = (process.env.GATEWAY_PUBLIC_URL ?? "http://localhost:8000").replace(/\/$/, "") + "/v1";
  return <><h1>Developer integration</h1><p>Gateway base URL <code>{url}</code></p>
    <p className="muted">Set GATEWAY_API_KEY to your generated gateway key. Select an enabled model in your workspace. Use auto only when automatic routing is enabled.</p>
    <CopyCode title="Python" code={`import os
from openai import OpenAI

client = OpenAI(base_url="${url}", api_key=os.environ["GATEWAY_API_KEY"])
result = client.chat.completions.create(
    model="${model}",
    messages=[{"role":"user","content":"Hello"}],
)
print(result.choices[0].message.content)

for chunk in client.chat.completions.create(
    model="${model}", messages=[{"role":"user","content":"Hello"}], stream=True,
):
    print(chunk.choices[0].delta.content or "", end="")
`} />
    <CopyCode title="JavaScript" code={`import OpenAI from "openai";
const client = new OpenAI({ baseURL: "${url}", apiKey: process.env.GATEWAY_API_KEY });
const response = await client.chat.completions.create({
  model: "${model}",
  messages: [{ role: "user", content: "Hello" }],
});
console.log(response.choices[0].message.content);
`} />
    <CopyCode title="curl (Bash)" code={`curl -i "${url}/chat/completions" \\
  -H "Authorization: Bearer $GATEWAY_API_KEY" \\
  -H "Content-Type: application/json" \\
  -H "X-Gateway-Cache-Control: bypass" \\
  -d '{"model":"${model}","messages":[{"role":"user","content":"Hello"}]}'
`} />
    <CopyCode title="PowerShell" code={`$body = @{ model = '${model}'; messages = @(@{ role = 'user'; content = 'Hello' }) } | ConvertTo-Json -Depth 5
$response = Invoke-WebRequest -Uri '${url}/chat/completions' -Method Post -ContentType 'application/json' -Headers @{ Authorization = "Bearer $env:GATEWAY_API_KEY" } -Body $body
$response.Headers
$response.Content
`} />
  </>;
}
