import Link from "next/link";
import type { ReactNode } from "react";
import { CustomerAuthForm } from "@/components/customer-auth-form";
import { customerData, customerGateway } from "@/lib/customer-gateway";

const navigation = [
  ["/dashboard", "Overview"], ["/dashboard/providers", "Provider connections"],
  ["/dashboard/models", "Models & optimization"], ["/dashboard/api-keys", "Gateway API keys"],
  ["/dashboard/playground", "Playground"], ["/dashboard/usage", "Usage"],
  ["/dashboard/requests", "Requests"], ["/dashboard/integration", "Integration"],
  ["/dashboard/settings", "Account settings"],
  ["/dashboard/cache", "Cache"],
] as const;

export default async function Layout({ children }: { children: ReactNode }) {
  const client = await customerGateway();
  const identity = await customerData(client.GET("/auth/customer/me"));
  const mode = process.env.DASHBOARD_BYOK_MODE;
  return <div className="shell">
    <a className="skip" href="#customer-main">Skip to content</a>
    <aside className="sidebar">
      <Link className="brand" href="/dashboard">LLM Gateway</Link>
      <nav aria-label="Customer workspace">{navigation.map(([href, title]) => <Link href={href} key={href}>{title}</Link>)}</nav>
      <div className="sidebar-account"><span>{identity.email}</span><CustomerAuthForm action="logout" /></div>
    </aside>
    <main id="customer-main" className="workspace stack">
      {mode === "demo" && <p className="notice"><strong>Demo Mode</strong> · Scripted provider responses</p>}
      {mode === "real" && <p className="notice"><strong>Real Provider Mode</strong> · Your provider account may incur charges</p>}
      {children}
    </main>
  </div>;
}
