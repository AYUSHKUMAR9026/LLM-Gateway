"use client";

import { useRef, useState, type FormEvent } from "react";
import { customerMutation, CustomerMutationError } from "@/lib/customer-mutate";
import type { components } from "@/lib/openapi";

type RequestDetail = components["schemas"]["CustomerRequestDetail"];

type Message = { role: "user" | "assistant"; content: string };

export function Playground({ models, automatic, defaultModel }: { models: components["schemas"]["ModelView"][]; automatic: boolean; defaultModel?: string | null }) {
  const [conversation, setConversation] = useState(false);
  const [history, setHistory] = useState<Message[]>([]);
  const [output, setOutput] = useState("");
  const [attempts, setAttempts] = useState<RequestDetail["attempts"]>([]);
  const [metadata, setMetadata] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const controller = useRef<AbortController | null>(null);
  async function loadAccounting(id: string | undefined, signal: AbortSignal) {
    if (!id) return;
    for (let attempt = 0; attempt < 6; attempt++) {
      if (signal.aborted) return;
      try {
        const response = await fetch(`/api/customer/requests/${id}`, { cache: "no-store", signal });
        if (response.ok) {
          const detail = await response.json() as RequestDetail;
          setAttempts(detail.attempts);
          setMetadata(previous => ({ ...previous,
            "selected-model": detail.resolved_model ?? "?",
            ...Object.fromEntries(Object.entries(detail.execution_diagnostics ?? {}).filter(([, value]) => typeof value !== "object").map(([key,value]) => [key.replaceAll("_", "-"), String(value ?? "?")])),
            "time-to-first-token-ms": String(detail.time_to_first_token_ms ?? "?"),
            "routing-reasons": (detail.route_reasons ?? []).join(", "),
            "accounted-provider-cost": String(detail.cost),
            "estimated-savings": String(detail.saved_cost ?? 0),
            "accounted-tokens": String(detail.prompt_tokens + detail.completion_tokens),
            ...(detail.cache_lookup_reason ? { "cache-lookup": detail.cache_lookup_reason } : {}),
            ...(detail.cache_write_status ? { "cache-storage": detail.cache_write_status } : {}),
            ...(detail.cache_skip_reason ? { "cache-diagnostic": detail.cache_skip_reason } : {}),
          }));
          return;
        }
      } catch { return; }
      await new Promise(resolve => setTimeout(resolve, 350));
    }
  }
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const user: Message = { role: "user", content: String(data.get("prompt")) };
    const messages = conversation ? [...history, user] : [user];
    const streaming = data.get("stream") === "on";
    const system = String(data.get("system") ?? "");
    const abort = new AbortController();
    controller.current = abort;
    setPending(true); setError(""); setOutput(""); setMetadata({}); setAttempts([]);
    const started = performance.now();
    let text = "";
    try {
      const response = await customerMutation("playground", "POST", {
        confirmed: data.get("confirmed") === "on",
        chat: { model: data.get("model"), messages: [...(system ? [{ role: "system", content: system }] : []), ...messages],
          reasoning_effort: data.get("reasoning_effort") || null,
          temperature: Number(data.get("temperature")), max_tokens: Number(data.get("max_tokens")), stream: streaming, ...(streaming ? { stream_options: { include_usage: true } } : {}) },
      }, abort.signal);
      const fields = Object.fromEntries([...response.headers].filter(([key]) => key.startsWith("x-gateway-")));
      setMetadata({ ...fields, "requested-model": String(data.get("model")), "response-source": fields["x-gateway-cache"] === "hit-exact" ? "Exact cache" : fields["x-gateway-cache"] === "hit-semantic" ? "Semantic cache" : "Provider" });
      if (!streaming) {
        const completion = await response.json();
        text = completion.choices?.[0]?.message?.content ?? "";
        setOutput(text);
        if (conversation) setHistory([...messages, { role: "assistant", content: text }]);
        setMetadata(previous => ({ ...previous, tokens: String(fields["x-gateway-cache"]?.startsWith("hit-") ? 0 : completion.usage?.total_tokens ?? "?"),
          latency_ms: String(Math.round(performance.now() - started)) }));
        await loadAccounting(fields["x-gateway-request-id"], abort.signal);
        return;
      }
      const reader = response.body?.getReader();
      if (!reader) throw new Error("No response stream.");
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const packets = buffer.split("\n\n"); buffer = packets.pop() ?? "";
        for (const packet of packets) {
          if (!packet.startsWith("data: ")) continue;
          const payload = packet.slice(6);
          if (payload === "[DONE]") continue;
          const chunk = JSON.parse(payload);
          if (chunk.error) {
            setMetadata(previous => ({ ...previous, error_code: chunk.error.code ?? "provider_error" }));
            throw new Error(chunk.error.message);
          }
          text += chunk.choices?.[0]?.delta?.content ?? "";
          setOutput(text);
          if (chunk.usage) setMetadata(previous => ({ ...previous, tokens: String(fields["x-gateway-cache"]?.startsWith("hit-") ? 0 : chunk.usage.total_tokens) }));
        }
      }
      if (conversation) setHistory([...messages, { role: "assistant", content: text }]);
      setMetadata(previous => ({ ...previous, latency_ms: String(Math.round(performance.now() - started)) }));
      await loadAccounting(fields["x-gateway-request-id"], abort.signal);
    } catch (error) {
      if (!abort.signal.aborted) {
        if (error instanceof CustomerMutationError) setMetadata(error.metadata);
        setError(error instanceof Error ? error.message : "Generation failed.");
      }
    } finally { setPending(false); controller.current = null; }
  }
  return <div className="grid-two">
    <form className="panel stack" onSubmit={submit}>
      {!models.some(model => model.enabled) && <p className="notice">Enable an eligible model in Models &amp; optimization before generating.</p>}
      <label>Model<select name="model" required defaultValue={models.some(model => model.enabled && model.name === defaultModel) ? defaultModel ?? undefined : undefined}>{automatic && <option value="auto">Automatic routing</option>}
        {models.filter(model => model.enabled).map(model => <option key={model.name}>{model.name}</option>)}</select></label>
      <label>Execution mode<select value={conversation ? "conversation" : "single"} disabled={pending} onChange={event => { setConversation(event.target.value === "conversation"); setHistory([]); }}><option value="single">Single request</option><option value="conversation">Conversation</option></select></label>
      <label>System prompt<textarea name="system" /></label>
      <label>Prompt<textarea name="prompt" required /></label>
      <label>Temperature<input name="temperature" type="number" min={0} max={2} step={0.1} defaultValue={0} /></label>
      <label>Reasoning effort<select name="reasoning_effort" defaultValue="auto"><option value="auto">Automatic</option><option value="">Provider default</option><option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option></select><small>Automatic chooses effort from the prompt. Supported models receive the selected effort.</small></label>
      <label>Maximum tokens<input name="max_tokens" type="number" min={1} max={4096} defaultValue={2048} /><small>Responses cut off by the token limit are not cached. Reasoning tokens also count against the limit.</small></label>
      <label><span><input name="stream" type="checkbox" defaultChecked /> Stream response</span></label>
      <label><span><input name="confirmed" type="checkbox" required /> I understand this may incur provider charges.</span></label>
      <div className="actions"><button disabled={pending || !models.some(model => model.enabled)}>Generate</button>
        <button type="button" className="secondary" disabled={!pending} onClick={() => controller.current?.abort()}>Stop</button>
        <button type="button" className="secondary" disabled={pending} onClick={() => { setHistory([]); setOutput(""); setMetadata({}); setAttempts([]); }}>Reset history</button></div>
    </form>
    <section className="panel stack"><h2>Response</h2>
      {error && <p className="notice error" role="alert">{error}</p>}
      {history.length > 2 && <p className="muted">{history.length / 2} conversation turns</p>}
      {history.length > 2 && <details><summary>Conversation history</summary><div className="stack">
        {history.slice(0, -2).map((message, index) => <div key={index}><strong>{message.role}</strong><pre>{message.content}</pre></div>)}
      </div></details>}
      <pre aria-live="polite">{output || "Your response will appear here."}</pre>
      {metadata["x-gateway-semantic-shadow"] === "would_hit" && <p className="notice">Shadow match accepted. This response was generated by the provider; semantic serving is not active for this request.</p>}
      {metadata["x-gateway-request-id"] && <a href={`/dashboard/requests/${metadata["x-gateway-request-id"]}`}>View accounted usage and request details</a>}
      {attempts.length > 0 && <div className="table-wrap"><table><thead><tr><th>Provider/model</th><th>Outcome</th><th>Duration</th><th>HTTP</th></tr></thead><tbody>{attempts.map(attempt => <tr key={attempt.id}><td>{attempt.provider}<br />{attempt.upstream_model}</td><td>{attempt.error_type ?? attempt.status}</td><td>{attempt.latency_ms} ms</td><td>{attempt.http_status ?? "?"}</td></tr>)}</tbody></table></div>}
      <dl className="facts">{Object.entries(metadata).map(([name, value]) => <div key={name}><dt>{name.replace("x-gateway-", "")}</dt><dd>{value}</dd></div>)}</dl>
    </section>
  </div>;
}
