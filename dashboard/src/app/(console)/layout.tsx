import { Activity, Blocks, ChartNoAxesCombined, ClipboardList, Gauge, Settings, Shield, Users } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { adminGateway, unwrap } from "@/lib/gateway";
import { ActionForm } from "@/components/action-form";

const navigation = [
  ["/", "Overview", Gauge], ["/tenants", "Tenants", Users], ["/models", "Models and Providers", Blocks],
  ["/insights", "Insights", ChartNoAxesCombined], ["/requests", "Requests", Activity], ["/audit", "Audit", ClipboardList],
  ["/system", "System", Settings], ["/account", "Account", Shield],
] as const;

export default async function ConsoleLayout({ children }: { children: ReactNode }) {
  const client = await adminGateway();
  const identity = await unwrap(client.GET("/auth/admin/me"));
  return <div className="shell">
    <a className="skip" href="#main-content">Skip to main content</a>
    <aside className="sidebar">
      <Link className="brand" href="/"><Blocks size={21} aria-hidden="true" /> LLM Gateway</Link>
      <nav aria-label="Console">{navigation.map(([href, title, Icon]) => <Link key={href} href={href} prefetch={false}>
        <Icon size={17} aria-hidden="true" /> {title}
      </Link>)}</nav>
      <div className="sidebar-account"><span>{identity.username}</span><ActionForm action="logout" label="Sign out" compact /></div>
    </aside>
    <main id="main-content" className="workspace">{children}</main>
  </div>;
}
