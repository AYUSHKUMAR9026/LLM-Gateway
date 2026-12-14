import Link from "next/link";
import { Chart } from "@/components/chart";
import { Heading, Panel, value, type Query } from "@/components/views";
import { adminGateway, unwrap } from "@/lib/gateway";
import { date, display, hourRange, money, number, percent } from "@/lib/format";

export default async function Overview({ searchParams }: { searchParams: Promise<Query> }) {
  const range = value(await searchParams, "range");
  const { interval, ...query } = hourRange(range);
  const client = await adminGateway();
  const [overview, requests, cost, models, tiers, cache, deployments] = await Promise.all([
    unwrap(client.GET("/admin/overview", { params: { query } })),
    unwrap(client.GET("/admin/timeseries", { params: { query: { ...query, interval, metric: "requests" } } })),
    unwrap(client.GET("/admin/timeseries", { params: { query: { ...query, interval, metric: "cost" } } })),
    unwrap(client.GET("/admin/distribution", { params: { query: { ...query, by: "model", limit: 12 } } })),
    unwrap(client.GET("/admin/distribution", { params: { query: { ...query, by: "tier", limit: 12 } } })),
    unwrap(client.GET("/admin/distribution", { params: { query: { ...query, by: "cache_status", limit: 12 } } })),
    unwrap(client.GET("/admin/deployments")),
  ]);
  const metrics = overview.current;
  const cards = [
    ["Requests", number(metrics.requests), "requests"],
    ["Total cost", money(metrics.cost), "cost"],
    ["Savings vs. baseline", percent(metrics.savings_percent, 1), "savings_percent"],
    ["Cache hit rate", percent(metrics.cache_hit_rate), "cache_hit_rate"],
    ["Quality pass rate", percent(metrics.quality_pass_rate), "quality_pass_rate"],
    ["p95 latency", metrics.p95_latency_ms == null ? "—" : `${number(metrics.p95_latency_ms)} ms`, "p95_latency_ms"],
    ["Error rate", percent(metrics.error_rate), "error_rate"],
  ];
  const spread = [["By model", models], ["By tier", tiers], ["By cache status", cache]] as const;
  return <div className="stack">
    <Heading title="Overview"><p className="muted">{date(overview.window.start)} to {date(overview.window.end)} UTC</p>
      <nav className="actions ranges" aria-label="Time range">{[["24h", "24 hours"], ["7d", "7 days"], ["30d", "30 days"]].map(([key, title]) =>
        <Link key={key} aria-current={(range ?? "24h") === key ? "true" : undefined} href={`/?range=${key}`}>{title}</Link>
      )}</nav>
    </Heading>
    {overview.demo_tenants_present && <p className="notice" role="status">Demo tenants are present. This view may include synthetic traffic.</p>}
    <div className="metrics-grid">{cards.map(([label, formatted, key]) => {
      const delta = overview.delta_percent[key];
      return <section className="panel metric" key={key}>
        <h2>{label}</h2><strong>{formatted}</strong>
        <p>{delta == null ? "Change unavailable" : `${delta > 0 ? "+" : ""}${percent(delta, 1)} vs. prior period`}</p>
        {key === "savings_percent" && <small>Notional baseline {money(metrics.baseline_cost)} · Coverage unavailable</small>}
      </section>;
    })}</div>
    <Panel title="Provider health"><div className="health-strip">
      {deployments.length ? deployments.map((row, index) => <span key={index}>
        <strong>{display(row.provider)} / {display(row.id)}</strong> · {row.disabled || row.enabled === false ? "Disabled" : row.available === false ? "Unavailable" : display(row.circuit_state ?? row.circuit ?? "Available")}
      </span>) : <p className="empty">No deployments configured.</p>}
    </div></Panel>
    <div className="grid-two">
      {([["Requests over time", requests, "requests"], ["Cost over time", cost, "USD"]] as const).map(([title, series, unit]) =>
        <Panel title={title} key={title}><Chart title={title} unit={unit} points={series.data.map((point) => ({
          label: date(point.time), value: point.value == null ? null : Number(point.value),
        }))} /></Panel>)}
    </div>
    <div className="grid-three">{spread.map(([title, distribution]) => <Panel title={title} key={title}>
      <Chart title={title} mode="bar" unit="requests" points={distribution.data.map((row) => ({ label: row.group, value: row.metrics.requests ?? 0 }))} />
      {distribution.has_more && <p className="muted">Showing the first 12 groups.</p>}
    </Panel>)}</div>
  </div>;
}
