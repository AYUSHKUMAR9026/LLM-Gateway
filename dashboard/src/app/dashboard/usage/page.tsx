import { customerData, customerGateway } from "@/lib/customer-gateway";
import { Chart } from "@/components/chart";
import { date } from "@/lib/format";

export default async function Usage({ searchParams }: { searchParams: Promise<{ days?: string }> }) {
  const { days } = await searchParams;
  const range = days === "7" ? 7 : days === "30" ? 30 : 1;
  const client = await customerGateway();
  const end = new Date(); end.setUTCMinutes(0, 0, 0); end.setUTCHours(end.getUTCHours() + 1);
  const start = new Date(end.getTime() - range * 24 * 60 * 60 * 1000);
  const query = { from: start.toISOString(), to: end.toISOString() };
  const [overview, distribution, models, series, outcomes] = await Promise.all([
    customerData(client.GET("/customer/overview", { params: { query } })),
    customerData(client.GET("/customer/distribution", { params: { query: { ...query, by: "provider" } } })),
    customerData(client.GET("/customer/distribution", { params: { query: { ...query, by: "model" } } })),
    customerData(client.GET("/customer/timeseries", { params: { query: { ...query, metric: "requests", interval: range === 1 ? "hour" : "day" } } })),
    customerData(client.GET("/customer/distribution", { params: { query: { ...query, by: "outcome" } } })),
  ]);
  const metrics = overview.current;
  return <><h1>Usage and savings</h1><p className="muted">UTC ranges. Rollups update periodically. Configured model prices estimate cost; provider invoices can differ.</p>
    <form className="panel filters"><label>Time range<select name="days" defaultValue={String(range)}><option value="1">Last 24 hours</option><option value="7">Last 7 days</option><option value="30">Last 30 days</option></select></label><button>Apply</button></form>
    {overview.demo_tenants_present && <p role="status" className="notice">Demo workspace. Usage and cost figures are synthetic.</p>}
    <div className="metrics-grid">{[
      ["Requests", metrics.requests], ["Successful", outcomes.data.find(row => row.group === "success")?.metrics.requests ?? 0], ["Failures", metrics.error_count],
      ["Tokens", metrics.prompt_tokens + metrics.completion_tokens], ["Accounted cost", `$${metrics.cost}`],
      ["Estimated savings", `$${metrics.total_savings}`], ["Cache savings", `$${metrics.cache_saved_cost}`],
      ["Routing and cascade savings", `$${metrics.routing_cascade_savings}`],
      ["Baseline coverage", metrics.baseline_coverage == null ? "—" : `${(metrics.baseline_coverage * 100).toFixed(1)}%`],
      ["Quality pass rate", metrics.quality_pass_rate == null ? "—" : `${(metrics.quality_pass_rate * 100).toFixed(1)}%`],
      ["Average latency", metrics.average_latency_ms == null ? "—" : `${metrics.average_latency_ms.toFixed(0)} ms`],
      ["P95 latency", metrics.p95_latency_ms == null ? "—" : `${metrics.p95_latency_ms.toFixed(0)} ms`],
      ["Exact cache hit rate", metrics.cache_hit_rate == null ? "—" : `${(metrics.cache_hit_rate * 100).toFixed(1)}%`],
    ].map(([label, value]) => <section className="panel metric" key={label}><h2>{label}</h2><strong>{value}</strong></section>)}</div>
    <section className="panel stack"><h2>By provider</h2>{distribution.data.length === 0 ? <p className="empty">No usage data yet.</p> : <div className="table-wrap"><table><thead><tr><th>Provider</th><th>Requests</th><th>Accounted cost</th></tr></thead>
      <tbody>{distribution.data.map(row => <tr key={row.group}><td>{row.group}</td><td>{row.metrics.requests}</td><td>{row.metrics.cost}</td></tr>)}</tbody></table></div>}</section>
    <section className="panel stack"><h2>Requests over time</h2><Chart title="Requests" range={series.window} points={series.data.map(point => ({ label: date(point.time), value: point.value == null ? null : Number(point.value) }))} /></section>
    <section className="panel stack"><h2>By model</h2>{models.data.length === 0 ? <p className="empty">No model usage yet.</p> : <div className="table-wrap"><table><thead><tr><th>Model</th><th>Requests</th><th>Tokens</th><th>Accounted cost</th></tr></thead>
      <tbody>{models.data.map(row => <tr key={row.group}><td>{row.group}</td><td>{row.metrics.requests}</td><td>{row.metrics.prompt_tokens + row.metrics.completion_tokens}</td><td>{row.metrics.cost}</td></tr>)}</tbody></table></div>}</section>
  </>;
}
