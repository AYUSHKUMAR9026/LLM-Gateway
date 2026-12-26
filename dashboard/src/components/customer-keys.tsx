"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { customerMutation } from "@/lib/customer-mutate";
import type { components } from "@/lib/openapi";

export function CustomerKeys({ keys }: { keys: components["schemas"]["KeyView"][] }) {
  const router = useRouter();
  const [raw, setRaw] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    setPending(true); setError(""); setRaw("");
    try {
      const expiry = data.get("expires_at");
      const result = await customerMutation("keys", "POST", {
        name: data.get("name"), expires_at: expiry ? new Date(String(expiry)).toISOString() : null,
      });
      const key: components["schemas"]["KeyCreated"] = await result.json();
      setRaw(key.key); form.reset(); router.refresh();
    } catch (error) { setError(error instanceof Error ? error.message : "Unable to create key."); }
    finally { setPending(false); }
  }
  async function revoke(id: string) {
    if (!window.confirm("Revoke this gateway API key?")) return;
    setPending(true); setError("");
    try { await customerMutation(`keys/${id}/revoke`, "POST", {}); router.refresh(); }
    catch (error) { setError(error instanceof Error ? error.message : "Unable to revoke key."); }
    finally { setPending(false); }
  }
  return <>
    <form className="panel stack" onSubmit={create}><h2>Create key</h2>
      <label>Name<input name="name" required maxLength={200} /></label>
      <label>Expiration (optional)<input name="expires_at" type="datetime-local" /></label>
      <button disabled={pending}>Generate gateway API key</button>
    </form>
    {error && <p role="alert" className="notice error">{error}</p>}
    {raw && <section className="notice stack"><strong>Copy your key now</strong><code className="key-value">{raw}</code>
      <div className="actions"><button onClick={() => navigator.clipboard.writeText(raw)}>Copy key</button><button className="secondary" onClick={() => setRaw("")}>Dismiss</button></div>
    </section>}
    <section className="panel stack"><h2>Your keys</h2>{keys.length === 0 ? <p className="empty">No API keys yet.</p> : <div className="table-wrap"><table><thead><tr><th>Name</th><th>Prefix</th><th>Status</th><th>Created</th><th>Last used</th><th>Action</th></tr></thead>
      <tbody>{keys.map(key => <tr key={key.id}><td>{key.name}</td><td>{key.key_prefix}…</td><td>{key.status}</td><td>{key.created_at}</td><td>{key.last_used_at ?? "Never"}</td><td><button disabled={pending || key.status === "revoked"} onClick={() => revoke(key.id)}>Revoke</button></td></tr>)}</tbody>
    </table></div>}</section>
  </>;
}
