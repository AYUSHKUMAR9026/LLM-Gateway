"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { customerMutation } from "@/lib/customer-mutate";
import type { components } from "@/lib/openapi";

const providers = [
  ["gemini", "Google Gemini", "https://aistudio.google.com/apikey"],
  ["groq", "Groq", "https://console.groq.com/keys"],
  ["openai", "OpenAI", "https://platform.openai.com/api-keys"],
] as const;

type Connection = components["schemas"]["ConnectionView"];

export function ProviderConnections({ connections }: { connections: Connection[] }) {
  const router = useRouter();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  async function execute(path: string, method: string, body?: unknown) {
    setPending(true); setError("");
    try { await customerMutation(path, method, body); router.refresh(); return true; }
    catch (error) { setError(error instanceof Error ? error.message : "Request failed."); return false; }
    finally { setPending(false); }
  }
  async function save(event: FormEvent<HTMLFormElement>, provider: string) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = Object.fromEntries(new FormData(form));
    if (await execute("providers", "POST", { ...values, provider })) form.reset();
  }
  async function replace(event: FormEvent<HTMLFormElement>, id: string) {
    event.preventDefault();
    const form = event.currentTarget;
    if (await execute(`providers/${id}`, "PATCH", Object.fromEntries(new FormData(form)))) form.reset();
  }
  return <>
    {error && <p className="notice error" role="alert">{error}</p>}
    <div className="grid-three">{providers.map(([provider, name, url]) => <section className="panel stack" key={provider}>
      <h2>{name}</h2><a href={url} target="_blank" rel="noreferrer">Manage provider keys</a>
      <form className="stack" onSubmit={event => save(event, provider)}>
        <label>Connection name<input name="display_name" required maxLength={100} /></label>
        <label>Provider API key<input name="api_key" type="password" autoComplete="off" required minLength={12} maxLength={4096} /></label>
        <button disabled={pending}>Save connection</button>
      </form>
      {connections.filter(connection => connection.provider === provider).map(connection => <div className="panel stack" key={connection.id}>
        <strong>{connection.display_name}</strong><code>{connection.masked_key}</code>
        <p>{connection.status} · {connection.enabled ? "Enabled" : "Disabled"}</p>
        {connection.verified_at && <small>Last tested {new Date(connection.verified_at).toLocaleString()}</small>}
        {connection.verification_error && <p className="notice error">{connection.verification_error.replaceAll("_", " ")}</p>}
        <div className="actions">
          <button disabled={pending || !connection.enabled} onClick={() => execute(`providers/${connection.id}/verify`, "POST", {})}>Test connection</button>
          <button className="secondary" disabled={pending} onClick={() => execute(`providers/${connection.id}`, "PATCH", { enabled: !connection.enabled })}>{connection.enabled ? "Disable" : "Enable"}</button>
          <button className="secondary" disabled={pending} onClick={() => { if (window.confirm("Delete this provider connection?")) void execute(`providers/${connection.id}`, "DELETE"); }}>Delete</button>
        </div>
        <details><summary>Replace key</summary><form className="stack" onSubmit={event => replace(event, connection.id)}>
          <label>New provider key<input name="api_key" type="password" required minLength={12} autoComplete="off" /></label>
          <button disabled={pending}>Replace key</button>
        </form></details>
      </div>)}
    </section>)}</div>
  </>;
}
