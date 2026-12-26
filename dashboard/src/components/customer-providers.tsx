"use client";

import { useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { customerMutation } from "@/lib/customer-mutate";
import type { components } from "@/lib/openapi";

const providers = [
  ["gemini", "Google Gemini", "https://aistudio.google.com/apikey"],
  ["groq", "Groq", "https://console.groq.com/keys"],
  ["openai", "OpenAI", "https://platform.openai.com/api-keys"],
] as const;

type Connection = components["schemas"]["ConnectionView"];
type Provider = Connection["provider"];
const keyPrefixes = { gemini: ["AIza", "AQ."], groq: ["gsk_"], openai: ["sk-"] };

function CredentialFields({ provider, id, real, pending, submit, reportError }: {
  provider: Provider; id?: string; real: boolean; pending: boolean;
  submit: (body: { api_key: string; display_name?: string }) => Promise<boolean>;
  reportError: (message: string) => void;
}) {
  const [name, setName] = useState("");
  const [secret, setSecret] = useState("");
  const nameInput = useRef<HTMLInputElement>(null);
  const secretInput = useRef<HTMLInputElement>(null);
  const fieldId = `provider-${provider}-${id ?? "new"}`;
  async function save() {
    const key = secret.trim();
    if (secretInput.current?.value !== secret || (!id && nameInput.current?.value !== name)) {
      reportError("Unexpected autofill detected. Clear the fields and enter your provider credentials manually.");
      return;
    }
    if ((!id && !name.trim()) || key.length < 12 || key.length > 4096 || (real && !keyPrefixes[provider].some(prefix => key.startsWith(prefix)))) {
      reportError("Enter a connection name and a valid provider API key from your provider account.");
      return;
    }
    if (await submit({ api_key: key, ...(!id && { display_name: name.trim() }) })) {
      setSecret(""); setName("");
      if (secretInput.current) secretInput.current.value = "";
      if (nameInput.current) nameInput.current.value = "";
    }
  }
  return <div className="stack" role="group" aria-label={id ? "Replace provider credential" : "New provider connection"}>
    {!id && <label htmlFor={`${fieldId}-label`}>Connection name<input ref={nameInput} id={`${fieldId}-label`} name={`${fieldId}-label`} autoComplete="off" maxLength={100} value={name} onChange={event => setName(event.target.value)} /></label>}
    <label htmlFor={`${fieldId}-token`}>{id ? "New provider key" : "Provider API key"}<input ref={secretInput} id={`${fieldId}-token`} name={`${fieldId}-token`} type="password" autoComplete="new-password" data-1p-ignore="true" data-lpignore="true" data-bwignore="true" spellCheck={false} autoCapitalize="none" maxLength={4096} value={secret} onChange={event => setSecret(event.target.value)} /></label>
    <button type="button" disabled={pending} onClick={() => void save()}>{id ? "Replace key" : "Save connection"}</button>
  </div>;
}

export function ProviderConnections({ connections, real }: { connections: Connection[]; real: boolean }) {
  const router = useRouter();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  async function execute(path: string, method: string, body?: unknown) {
    setPending(true); setError("");
    try { await customerMutation(path, method, body); router.refresh(); return true; }
    catch (error) { setError(error instanceof Error ? error.message : "Request failed."); return false; }
    finally { setPending(false); }
  }
  return <>
    {error && <p className="notice error" role="alert">{error}</p>}
    <div className="grid-three">{providers.map(([provider, name, url]) => <section className="panel stack" key={provider}>
      <h2>{name}</h2><a href={url} target="_blank" rel="noreferrer">Manage provider keys</a>
      <CredentialFields provider={provider} real={real} pending={pending} submit={body => execute("providers", "POST", { ...body, provider })} reportError={setError} />
      {connections.filter(connection => connection.provider === provider).map(connection => <div className="panel stack" key={connection.id}>
        <strong>{connection.display_name}</strong><code>{connection.masked_key}</code>
        <p>{connection.status === "mock_verified" ? "mock_verified (demo only)" : connection.status === "verified" ? "verified (real provider)" : connection.status} · {connection.enabled ? "Enabled" : "Disabled"}{connection.platform_disabled && " · Blocked by platform"}</p>
        {(real && connection.status === "mock_verified" || !real && connection.status === "verified") && <p className="notice">Test this connection again for the current mode.</p>}
        {connection.status === "verified" && connection.discovered_models.length === 0 && <p className="notice">Credentials verified, but no compatible models were discovered. Test again to refresh model availability.</p>}
        {connection.discovered_models.length > 0 && <small>{connection.discovered_models.join(", ")}</small>}
        {connection.verified_at && <small>Last tested {new Date(connection.verified_at).toLocaleString()}</small>}
        {connection.verification_error && <p className="notice error">{connection.verification_error.replaceAll("_", " ")}</p>}
        <div className="actions">
          <button disabled={pending || !connection.enabled || connection.platform_disabled} onClick={() => execute(`providers/${connection.id}/verify`, "POST", {})}>Test connection</button>
          <button className="secondary" disabled={pending || connection.platform_disabled} onClick={() => execute(`providers/${connection.id}`, "PATCH", { enabled: !connection.enabled })}>{connection.enabled ? "Disable" : "Enable"}</button>
          <button className="secondary" disabled={pending} onClick={() => { if (window.confirm("Delete this provider connection?")) void execute(`providers/${connection.id}`, "DELETE"); }}>Delete</button>
        </div>
        <details><summary>Replace key</summary><CredentialFields provider={provider} id={connection.id} real={real} pending={pending} submit={body => execute(`providers/${connection.id}`, "PATCH", body)} reportError={setError} /></details>
      </div>)}
    </section>)}</div>
  </>;
}
