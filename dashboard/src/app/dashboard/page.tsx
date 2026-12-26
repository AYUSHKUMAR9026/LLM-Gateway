import Link from "next/link";
import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function Dashboard() {
  const client = await customerGateway();
  const [identity, connections, models, keys, requests] = await Promise.all([
    customerData(client.GET("/auth/customer/me")),
    client.GET("/customer/providers"), client.GET("/customer/models"),
    customerData(client.GET("/customer/keys")),
    customerData(client.GET("/customer/requests", { params: { query: { limit: 5 } } })),
  ]);
  const hasConnection = Boolean(connections.data?.length);
  const verified = connections.data?.some(connection => connection.status === "verified" || connection.status === "mock_verified");
  const hasModel = models.data?.some(model => model.enabled);
  const hasKey = keys.data.some(key => key.status === "active");
  const steps = [
    ["Connect a provider", "/dashboard/providers", hasConnection],
    ["Verify your provider connection", "/dashboard/providers", verified],
    ["Select eligible models", "/dashboard/models", hasModel],
    ["Create a gateway API key", "/dashboard/api-keys", hasKey],
    ["Send a request", "/dashboard/playground", requests.data.some(row => row.status === "success")],
    ["Integrate your application", "/dashboard/integration", false],
  ] as const;
  return <>
    <div className="page-heading"><h1>Welcome, {identity.full_name}</h1><p className="muted">Your self-service AI workspace</p></div>
    <section className="panel stack"><h2>Get started</h2>
      <ol className="detail-list">{steps.map(([label, href, done]) =>
        <li key={label}><Link href={href}>{label}</Link> · <span className="muted">{done ? "Complete" : "Pending"}</span></li>)}</ol>
      <p>You pay your connected providers directly. Gateway cost figures use configured token prices.</p>
    </section>
    <div className="metrics-grid">
      <section className="panel metric"><h2>Connected providers</h2><strong>{connections.data?.length ?? 0}</strong></section>
      <section className="panel metric"><h2>Enabled models</h2><strong>{models.data?.filter(model => model.enabled).length ?? 0}</strong></section>
      <section className="panel metric"><h2>Active gateway keys</h2><strong>{keys.data.filter(key => key.status === "active").length}</strong></section>
    </div>
    <section className="panel stack"><h2>Recent requests</h2>{requests.data.length === 0 ? <p className="empty">No recent requests.</p> :
      <ul className="detail-list">{requests.data.map(row => <li key={row.id}><Link href={`/dashboard/requests/${row.id}`}>{row.requested_model}</Link> · {row.status} · {row.latency_ms} ms</li>)}</ul>}
      <Link href="/dashboard/usage">View usage and savings</Link>
    </section>
  </>;
}
