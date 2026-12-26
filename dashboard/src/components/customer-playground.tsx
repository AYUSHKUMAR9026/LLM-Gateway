"use client";

import { useRef, useState, type FormEvent } from "react";
import { customerMutation, CustomerMutationError } from "@/lib/customer-mutate";
import type { components } from "@/lib/openapi";

type Message = { role: "user" | "assistant"; content: string };

export function Playground({ models, automatic, defaultModel }: { models: components["schemas"]["ModelView"][]; automatic: boolean; defaultModel?: string | null }) {
  const [history, setHistory] = useState<Message[]>([]);
  const [output, setOutput] = useState("");
  const [metadata, setMetadata] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const controller = useRef<AbortController | null>(null);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const user: Message = { role: "user", content: String(data.get("prompt")) };
    const messages = [...history, user];
    const streaming = data.get("stream") === "on";
    const system = String(data.get("system") ?? "");
    const abort = new AbortController();
    controller.current = abort;
    setPending(true); setError(""); setOutput(""); setMetadata({});
    const started = performance.now();
    let text = "";
    try {
      const response = await customerMutation("playground", "POST", {
        confirmed: data.get("confirmed") === "on",
        chat: { model: data.get("model"), messages: [...(system ? [{ role: "system", content: system }] : []), ...messages],
          reasoning_effort: data.get("reasoning_effort") || null,
          temperature: Number(data.get("temperature")), max_tokens: Number(data.get("max_tokens")), stream: streaming },
      }, abort.signal);
      const fields = Object.fromEntries([...response.headers].filter(([key]) => key.startsWith("x-gateway-")));
      setMetadata(fields);
      if (!streaming) {
        const completion = await response.json();
        text = completion.choices?.[0]?.message?.content ?? "";
        setOutput(text);
        setHistory([...messages, { role: "assistant", content: text }]);
        setMetadata(previous => ({ ...previous, tokens: String(completion.usage?.total_tokens ?? "—"),
          latency_ms: String(Math.round(performance.now() - started)) }));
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
          if (chunk.usage) setMetadata(previous => ({ ...previous, tokens: String(chunk.usage.total_tokens) }));
        }
      }
      setHistory([...messages, { role: "assistant", content: text }]);
      setMetadata(previous => ({ ...previous, latency_ms: String(Math.round(performance.now() - started)) }));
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
      <label>System prompt<textarea name="system" /></label>
      <label>Prompt<textarea name="prompt" required /></label>
      <label>Temperature<input name="temperature" type="number" min={0} max={2} step={0.1} defaultValue={0} /></label>
      <label>Reasoning effort<select name="reasoning_effort" defaultValue=""><option value="">Provider default</option><option value="low">Low</option><option value="medium">Medium</option><option value="high">High</option></select><small>Applies to Gemini 3.8 Flash and Groq GPT-OSS models.</small></label>
      <label>Maximum tokens<input name="max_tokens" type="number" min={1} max={4096} defaultValue={256} /></label>
      <label><span><input name="stream" type="checkbox" defaultChecked /> Stream response</span></label>
      <label><span><input name="confirmed" type="checkbox" required /> I understand this may incur provider charges.</span></label>
      <div className="actions"><button disabled={pending || !models.some(model => model.enabled)}>Generate</button>
        <button type="button" className="secondary" disabled={!pending} onClick={() => controller.current?.abort()}>Stop</button>
        <button type="button" className="secondary" disabled={pending} onClick={() => { setHistory([]); setOutput(""); setMetadata({}); }}>Clear</button></div>
    </form>
    <section className="panel stack"><h2>Response</h2>
      {error && <p className="notice error" role="alert">{error}</p>}
      {history.length > 2 && <p className="muted">{history.length / 2} conversation turns</p>}
      {history.length > 2 && <details><summary>Conversation history</summary><div className="stack">
        {history.slice(0, -2).map((message, index) => <div key={index}><strong>{message.role}</strong><pre>{message.content}</pre></div>)}
      </div></details>}
      <pre aria-live="polite">{output || "Your response will appear here."}</pre>
      {metadata["x-gateway-request-id"] && <a href={`/dashboard/requests/${metadata["x-gateway-request-id"]}`}>View accounted usage and request details</a>}
      <dl className="facts">{Object.entries(metadata).map(([name, value]) => <div key={name}><dt>{name.replace("x-gateway-", "")}</dt><dd>{value}</dd></div>)}</dl>
    </section>
  </div>;
}
