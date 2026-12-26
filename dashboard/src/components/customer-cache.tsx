"use client";

import { useState, type FormEvent } from "react";
import { customerMutation } from "@/lib/customer-mutate";

export function CustomerCache() {
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!window.confirm("Invalidate matching cache entries?")) return;
    const data = new FormData(event.currentTarget);
    const scope = String(data.get("scope"));
    setPending(true); setError(""); setStatus("");
    try {
      await customerMutation("cache/invalidate", "POST", { scope, reason: data.get("reason"),
        ...(scope === "model" ? { model: data.get("target") } : scope === "tag" ? { tag: data.get("target") } : {}) });
      setStatus("Cache generation updated.");
    } catch (error) { setError(error instanceof Error ? error.message : "Invalidation failed."); }
    finally { setPending(false); }
  }
  return <form className="panel stack" onSubmit={submit}><h2>Invalidate cache</h2>
    <label>Scope<select name="scope"><option value="tenant">Entire workspace</option><option value="model">Model</option><option value="tag">Tag</option></select></label>
    <label>Model alias or tag (when applicable)<input name="target" /></label>
    <label>Reason<input name="reason" required maxLength={200} /></label>
    <button disabled={pending}>Invalidate</button>
    {error && <p className="notice error" role="alert">{error}</p>}{status && <p className="notice" role="status">{status}</p>}
  </form>;
}
