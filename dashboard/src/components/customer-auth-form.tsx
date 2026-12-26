"use client";

import { useState, type FormEvent } from "react";
import Link from "next/link";

type Action = "register" | "login" | "verify-email" | "forgot-password" | "reset-password" | "resend-verification" | "logout";

export function CustomerAuthForm({ action }: { action: Action }) {
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [success, setSuccess] = useState(false);
  const register = action === "register";
  const password = register || action === "login" || action === "reset-password";
  const email = register || ["login", "forgot-password", "resend-verification"].includes(action);
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    const data = Object.fromEntries(new FormData(event.currentTarget));
    if (register && data.password !== data.confirm_password) {
      setError("Passwords must match.");
      return;
    }
    setPending(true);
    try {
      const csrf = await fetch("/api/csrf", { cache: "no-store" });
      if (!csrf.ok) throw new Error("Unable to verify request.");
      const { token } = await csrf.json();
      const response = await fetch(`/api/customer-auth/${action}`, {
        method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
        body: JSON.stringify(data),
      });
      if (!response.ok) {
        const result = await response.json();
        throw new Error(result.message ?? "Unable to complete request.");
      }
      if (action === "login" || action === "logout") {
        // eslint-disable-next-line @next/next/no-location-assign-relative-destination
        window.location.assign(action === "login" ? "/dashboard" : "/customer-login");
      } else {
        setSuccess(true);
      }
    } catch (error) {
      setError(error instanceof Error ? error.message : "Unable to complete request.");
    } finally {
      setPending(false);
    }
  }
  if (success) return <div className="stack">
    <p role="status" className="notice">{["register", "forgot-password", "resend-verification"].includes(action) ? "If eligible, check your email for a single-use token." : "Your account has been updated."}</p>
    <Link href={action === "register" || action === "resend-verification" ? "/verify-email" : action === "forgot-password" ? "/reset-password" : "/customer-login"}>Continue</Link>
  </div>;
  return <form className="stack" onSubmit={submit}>
    {register && <>
      <label>Full name<input name="full_name" autoComplete="name" required maxLength={200} /></label>
      <label>Workspace name<input name="workspace_name" autoComplete="organization" required maxLength={200} /></label>
    </>}
    {email && <label>Email<input name="email" type="email" autoComplete="email" required maxLength={320} /></label>}
    {["verify-email", "reset-password"].includes(action) && <label>Email token<input name="token" required minLength={32} maxLength={128} autoComplete="one-time-code" /></label>}
    {password && <label>Password<input name="password" type="password" autoComplete={action === "login" ? "current-password" : "new-password"} required minLength={action === "login" ? 1 : 12} maxLength={1024} /></label>}
    {register && <label>Confirm password<input name="confirm_password" type="password" autoComplete="new-password" required minLength={12} maxLength={1024} /></label>}
    {error && <p role="alert" className="notice error">{error}</p>}
    <button disabled={pending}>{pending ? "Please wait…" : action === "login" ? "Sign in" : action === "logout" ? "Sign out" : "Continue"}</button>
  </form>;
}
