"use client";

import { useState } from "react";

export function CopyCode({ code, title }: { code: string; title: string }) {
  const [copied, setCopied] = useState(false);
  return <section className="panel stack"><h2>{title}</h2><pre>{code}</pre>
    <button onClick={async () => { await navigator.clipboard.writeText(code); setCopied(true); }}>{copied ? "Copied" : "Copy code"}</button>
  </section>;
}
