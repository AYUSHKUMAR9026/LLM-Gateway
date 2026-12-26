import Link from "next/link";
import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function Dashboard() {
  const client = await customerGateway();
  const [identity, connections, models, keys, requests, overview, outcomes, budget] = await Promise.all([
    customerData(client.GET("/auth/customer/me")),
    customerData(client.GET("/customer/providers")), customerData(client.GET("/customer/models")),
    customerData(client.GET("/customer/keys")),
    customerData(client.GET("/customer/requests", { params: { query: { limit: 5 } } })),
    customerData(client.GET("/customer/overview")),
    customerData(client.GET("/customer/distribution", { params: { query: { by: "outcome" } } })),
    customerData(client.GET("/customer/budget")),
  ]);
  const hasConnection = Boolean(connections.length);
  const verified = connections.some(connection => connection.enabled && !connection.platform_disabled && connection.status === (process.env.DASHBOARD_BYOK_MODE === "demo" ? "mock_verified" : "verified"));
  const hasModel = models.some(model => model.enabled);
  const hasKey = keys.data.some(key => key.status === "active");
  const steps = [
    ["Connect a provider", "/dashboard/providers", hasConnection],
    ["Verify your provider connection", "/dashboard/providers", verified],
    ["Select eligible models", "/dashboard/models", hasModel],
    ["Create a gateway API key", "/dashboard/api-keys", hasKey],
    ["Send a request", "/dashboard/playground", requests.data.some(row => row.status === "success")],
    ["Integrate your application", "/dashboard/integration", requests.data.some(row => row.status === "success" && keys.data.some(key => key.id === row.api_key_id))],
  ] as const;
  return <>
    <div className="page-heading"><h1>Welcome, {identity.full_name}</h1><p className="muted">Your self-service AI workspace</p></div>
    <section className="panel stack"><h2>Get started</h2>
      <ol className="detail-list">{steps.map(([label, href, done]) =>
        <li key={label}><Link href={href}>{label}</Link> · <span className="muted">{done ? "Complete" : "Pending"}</span></li>)}</ol>
      <p>You pay your connected providers directly. Gateway cost figures use configured token prices.</p>
    </section>
    <div className="metrics-grid">
      <section className="panel metric"><h2>Connected providers</h2><strong>{connections.length ?? 0}</strong></section>
      <section className="panel metric"><h2>Enabled models</h2><strong>{models.filter(model => model.enabled).length ?? 0}</strong></section>
      <section className="panel metric"><h2>Active gateway keys</h2><strong>{keys.data.filter(key => key.status === "active").length}</strong></section>
      <section className="panel metric"><h2>Requests (last 24 hours)</h2><strong>{overview.current.requests}</strong></section>
      <section className="panel metric"><h2>Successful requests</h2><strong>{outcomes.data.find(row => row.group === "success")?.metrics.requests ?? 0}</strong></section>
      <section className="panel metric"><h2>Failed requests</h2><strong>{overview.current.error_count}</strong></section>
      <section className="panel metric"><h2>Tokens</h2><strong>{overview.current.prompt_tokens + overview.current.completion_tokens}</strong></section>
      <section className="panel metric"><h2>Accounted cost</h2><strong>${overview.current.cost}</strong></section>
      <section className="panel metric"><h2>Estimated savings</h2><strong>${overview.current.total_savings}</strong></section>
      <section className="panel metric"><h2>Monthly budget usage</h2><strong>{budget.accounting_available ? `$${String(budget.spend)} / ${budget.monthly_budget == null ? "No threshold" : `$${String(budget.monthly_budget)}`}` : "Unavailable"}</strong></section>
      <section className="panel metric"><h2>Exact cache hit rate</h2><strong>{overview.current.cache_hit_rate == null ? "—" : `${(100 * overview.current.cache_hit_rate).toFixed(1)}%`}</strong></section>
      <section className="panel metric"><h2>Quality pass rate</h2><strong>{overview.current.quality_pass_rate == null ? "—" : `${(100 * overview.current.quality_pass_rate).toFixed(1)}%`}</strong></section>
      <section className="panel metric"><h2>Average / p95 latency</h2><strong>{overview.current.average_latency_ms?.toFixed(0) ?? "—"} / {overview.current.p95_latency_ms?.toFixed(0) ?? "—"} ms</strong></section>
    </div>
    <section className="panel stack"><h2>Recent requests</h2>{requests.data.length === 0 ? <p className="empty">No recent requests.</p> :
      <ul className="detail-list">{requests.data.map(row => <li key={row.id}><Link href={`/dashboard/requests/${row.id}`}>{row.requested_model}</Link> · {row.status} · {row.latency_ms} ms</li>)}</ul>}
      <Link href="/dashboard/usage">View usage and savings</Link>
    </section>
  </>;
}
