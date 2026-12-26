import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function Usage() {
  const client = await customerGateway();
  const end = new Date(); end.setUTCMinutes(0, 0, 0); end.setUTCHours(end.getUTCHours() + 1);
  const start = new Date(end.getTime() - 24 * 60 * 60 * 1000);
  const query = { from: start.toISOString(), to: end.toISOString() };
  const [overview, distribution] = await Promise.all([
    customerData(client.GET("/customer/overview", { params: { query } })),
    customerData(client.GET("/customer/distribution", { params: { query: { ...query, by: "provider" } } })),
  ]);
  const metrics = overview.current;
  return <><h1>Usage and savings</h1><p className="muted">Last 24 hours, UTC. Rollups update periodically. Configured model prices estimate cost; provider invoices can differ.</p>
    {overview.demo_tenants_present && <p role="status" className="notice">Demo workspace. Usage and cost figures are synthetic.</p>}
    <div className="metrics-grid">{[
      ["Requests", metrics.requests], ["Successful", metrics.requests - metrics.error_count], ["Failures", metrics.error_count],
      ["Tokens", metrics.prompt_tokens + metrics.completion_tokens], ["Accounted cost", `$${metrics.cost}`],
      ["Estimated savings", `$${metrics.total_savings}`], ["Cache savings", `$${metrics.cache_saved_cost}`],
      ["P95 latency", metrics.p95_latency_ms == null ? "—" : `${metrics.p95_latency_ms.toFixed(0)} ms`],
      ["Exact cache hit rate", metrics.cache_hit_rate == null ? "—" : `${(metrics.cache_hit_rate * 100).toFixed(1)}%`],
    ].map(([label, value]) => <section className="panel metric" key={label}><h2>{label}</h2><strong>{value}</strong></section>)}</div>
    <section className="panel stack"><h2>By provider</h2>{distribution.data.length === 0 ? <p className="empty">No usage data yet.</p> : <div className="table-wrap"><table><thead><tr><th>Provider</th><th>Requests</th><th>Accounted cost</th></tr></thead>
      <tbody>{distribution.data.map(row => <tr key={row.group}><td>{row.group}</td><td>{row.metrics.requests}</td><td>{row.metrics.cost}</td></tr>)}</tbody></table></div>}</section>
  </>;
}
