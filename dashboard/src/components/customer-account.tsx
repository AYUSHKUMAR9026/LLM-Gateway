"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import type { components } from "@/lib/openapi";

type Session = { id: string; created_at: string; expires_at: string; revoked_at: string | null; current: boolean };

export function CustomerAccount({ identity, sessions }: { identity: components["schemas"]["CustomerPrincipal"]; sessions: Session[] }) {
  const router = useRouter();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  async function execute(action: string, body: unknown) {
    setPending(true); setError(""); setNotice("");
    try {
      const csrf = await fetch("/api/csrf", { cache: "no-store" });
      const { token } = await csrf.json();
      const response = await fetch(`/api/customer-auth/${action}`, { method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": token }, body: JSON.stringify(body) });
      if (!response.ok) throw new Error((await response.json()).message ?? "Request failed.");
      if (action === "deletion-request" || action === "change-password") {
        // eslint-disable-next-line @next/next/no-location-assign-relative-destination
        window.location.assign("/customer-login");
      } else { setNotice("Changes saved."); router.refresh(); }
    } catch (error) { setError(error instanceof Error ? error.message : "Request failed."); }
    finally { setPending(false); }
  }
  function submit(event: FormEvent<HTMLFormElement>, action: string) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = Object.fromEntries(new FormData(form));
    void execute(action, data);
    if (action !== "profile") form.reset();
  }
  return <>
    {error && <p className="notice error" role="alert">{error}</p>}{notice && <p className="notice" role="status">{notice}</p>}
    <div className="grid-two">
      <form className="panel stack" onSubmit={event => submit(event, "profile")}><h2>Profile and workspace</h2>
        <label>Name<input name="full_name" defaultValue={identity.full_name} required maxLength={200} /></label>
        <label>Workspace<input name="workspace_name" defaultValue={identity.workspace_name} required maxLength={200} /></label>
        <button disabled={pending}>Save profile</button>
      </form>
      <form className="panel stack" onSubmit={event => submit(event, "change-password")}><h2>Change password</h2>
        <label>Current password<input name="current_password" type="password" autoComplete="current-password" required /></label>
        <label>New password<input name="new_password" type="password" autoComplete="new-password" minLength={12} required /></label>
        <button disabled={pending}>Change password</button>
      </form>
    </div>
    <section className="panel stack"><h2>Sessions</h2><div className="table-wrap"><table><thead><tr><th>Created</th><th>Expires</th><th>Status</th><th>Action</th></tr></thead><tbody>
      {sessions.map(session => <tr key={session.id}><td>{session.created_at}</td><td>{session.expires_at}</td><td>{session.revoked_at ? "Revoked" : session.current ? "Current" : "Active"}</td><td>
        <button disabled={pending || Boolean(session.revoked_at)} onClick={() => execute("revoke-session", { id: session.id })}>Revoke</button></td></tr>)}
    </tbody></table></div></section>
    <form className="panel stack" onSubmit={event => submit(event, "deletion-request")}><h2>Request account deletion</h2>
      <p>This suspends the workspace, revokes sessions and gateway keys, and removes provider credentials. Historical accounting and audit records are retained for administrator review.</p>
      <label>Password<input type="password" name="password" required autoComplete="current-password" /></label>
      <label>Type DELETE MY WORKSPACE<input name="confirmation" pattern="DELETE MY WORKSPACE" required /></label>
      <button disabled={pending}>Request deletion</button>
    </form>
  </>;
}
