"use client";

import Link from "next/link";

export default function ErrorPage({ reset }: { reset: () => void }) {
  return <section className="panel stack">
    <h1>Dashboard data unavailable</h1>
    <p role="alert">The gateway could not load this page. Check the connection or sign in again.</p>
    <div className="actions"><button onClick={reset}>Try again</button><Link href="/login">Sign in</Link></div>
  </section>;
}
