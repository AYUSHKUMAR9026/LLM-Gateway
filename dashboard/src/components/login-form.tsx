"use client";

import { useState, type FormEvent } from "react";
import { loginSchema } from "@/lib/auth-schema";
import { mutate } from "@/lib/mutate";

export function LoginForm() {
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    const form = loginSchema.safeParse(Object.fromEntries(new FormData(event.currentTarget)));
    if (!form.success) {
      setError(form.error.issues[0].message);
      return;
    }
    setPending(true);
    try {
      await mutate("/api/auth/login", form.data);
      window.location.assign("/");
    } catch (error) {
      setError(error instanceof Error ? error.message : "Unable to sign in.");
      setPending(false);
    }
  }

  return <form className="stack" onSubmit={submit}>
    <label>Username<input name="username" autoComplete="username" required /></label>
    <label>Password<input name="password" type="password" autoComplete="current-password" required /></label>
    {error && <p role="alert" className="notice error">{error}</p>}
    <button disabled={pending}>{pending ? "Signing in…" : "Sign in"}</button>
  </form>;
}
