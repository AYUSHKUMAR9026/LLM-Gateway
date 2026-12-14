"use client";

import { useId, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { adminSchemas } from "@/lib/admin-schema";
import { passwordSchema, reasonSchema } from "@/lib/auth-schema";
import { mutate } from "@/lib/mutate";
import { Dialog } from "./dialog";

type Action = keyof typeof adminSchemas | "logout" | "change-password" | "revoke-session";
export type Field = {
  name: string; label: string; value?: string | number | boolean | null;
  options?: Array<string | [string, string]>; type?: string; required?: boolean;
  help?: string;
};

export function CopyOnce({ secret, onClose }: { secret: string; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState(false);
  return <Dialog title="Copy your new API key" onClose={onClose}>
    <p>Save this key now. It cannot be shown again after you close this window.</p>
    <code className="key-value">{copied ? "••••••••••••••••" : secret}</code>
    {error && <p role="alert">Copy failed. Select and copy the displayed key manually.</p>}
    {copied && <p role="status">Key copied.</p>}
    <div className="actions">
      <button type="button" disabled={copied} onClick={async () => {
        try { await navigator.clipboard.writeText(secret); setCopied(true); setError(false); }
        catch { setError(true); }
      }}>Copy key</button>
      <button type="button" className="secondary" onClick={onClose}>Done</button>
    </div>
  </Dialog>;
}

export function ActionForm({ action, label, fields = [], fixed = {}, confirm, compact = false }: {
  action: Action; label: string; fields?: Field[]; fixed?: Record<string, string>;
  confirm?: string; compact?: boolean;
}) {
  const formId = useId();
  const router = useRouter();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [queued, setQueued] = useState<Record<string, unknown> | null>(null);
  const [reason, setReason] = useState("");
  const [secret, setSecret] = useState("");
  const [simulation, setSimulation] = useState<unknown>(null);
  const [force, setForce] = useState(false);
  const auth = action === "logout" || action === "change-password" || action === "revoke-session";

  async function send(raw: Record<string, unknown>) {
    const schema = action === "change-password" ? passwordSchema.extend({ reason: reasonSchema })
      : action === "revoke-session" ? adminSchemas.revoke : action === "logout" ? null : adminSchemas[action];
    const checked = schema?.safeParse(raw);
    if (checked && !checked.success) {
      const issue = checked.error.issues[0];
      const field = fields.find((field) => field.name === issue.path[0]);
      setError(field ? `${field.label}. ${issue.message}` : issue.message);
      return;
    }
    setQueued(null);
    setReason("");
    setError("");
    setStatus("");
    setPending(true);
    try {
      const result = await mutate(`/api/${auth ? "auth" : "admin"}/${action}`, raw);
      if (action === "logout" || action === "change-password") {
        // Discard cached authenticated pages after the session is revoked.
        // eslint-disable-next-line @next/next/no-location-assign-relative-destination
        window.location.assign("/login");
      } else if (action === "key" && result && typeof result === "object" && "key" in result && typeof result.key === "string") {
        setSecret(result.key);
        router.refresh();
      } else if (action === "tenant" && result && typeof result === "object" && "id" in result && typeof result.id === "string") {
        router.push(`/tenants/${encodeURIComponent(result.id)}`);
      } else if (action === "simulate") setSimulation(result);
      else { setStatus("Action completed."); router.refresh(); }
    } catch (error) {
      setError(error instanceof Error ? error.message : "The action could not be completed.");
    } finally { setPending(false); }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const raw: Record<string, unknown> = { ...fixed, ...Object.fromEntries(data) };
    fields.filter(({ type }) => type === "checkbox").forEach(({ name }) => { raw[name] = data.has(name); });
    if (confirm || (action === "cache" && force)) {
      setError("");
      setReason("");
      setQueued(raw);
    } else void send(raw);
  }

  return <div className="stack">
    <form className={compact ? "actions" : "stack"} onSubmit={submit}>
      {fields.map((field) => {
        const id = `${formId}-${field.name}`;
        const value = typeof field.value === "boolean" ? undefined : field.value ?? undefined;
        const describedBy = field.help ? `${id}-help` : undefined;
        const common = { id, name: field.name, required: field.required, "aria-describedby": describedBy };
        return <div key={field.name} className="field">
          <label htmlFor={id}>{field.label}</label>
          {field.options ? <select {...common} defaultValue={value}>
            {field.options.map((option) => {
              const [key, name] = typeof option === "string" ? [option, option] : option;
              return <option key={key} value={key}>{name}</option>;
            })}
          </select> : field.type === "textarea" ? <textarea {...common} defaultValue={value} />
            : field.type === "checkbox" ? <input {...common} type="checkbox" defaultChecked={field.value === true}
              onChange={field.name === "force" ? (event) => setForce(event.target.checked) : undefined} />
            : <input {...common} type={field.type ?? "text"} defaultValue={value}
                autoComplete={field.name === "current_password" ? "current-password" : field.type === "password" ? "new-password" : undefined} />}
          {field.help && <small id={describedBy}>{field.help}</small>}
        </div>;
      })}
      <button type="submit" disabled={pending}>{pending ? "Working…" : label}</button>
    </form>
    {error && !queued && <p role="alert" className="notice error">{error}</p>}
    {status && <p role="status" className="notice">{status}</p>}
    {queued && <Dialog title="Confirm action" onClose={() => setQueued(null)}>
      <p>{confirm ?? "Forcing a lower similarity threshold increases the risk of incorrect cache hits."}</p>
      <label>Reason<input value={reason} onChange={(event) => setReason(event.target.value)} required maxLength={500} /></label>
      {error && <p role="alert" className="notice error">{error}</p>}
      <div className="actions">
        <button type="button" onClick={() => void send({ ...queued, reason })}>Confirm</button>
        <button type="button" className="secondary" onClick={() => setQueued(null)}>Cancel</button>
      </div>
    </Dialog>}
    {secret && <CopyOnce secret={secret} onClose={() => setSecret("")} />}
    {simulation !== null && <section aria-label="Simulation result"><h3>Simulation result</h3><pre>{JSON.stringify(simulation, null, 2)}</pre></section>}
  </div>;
}
