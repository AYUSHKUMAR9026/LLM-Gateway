import Link from "next/link";
import { Chart } from "@/components/chart";
import { OverviewPolling } from "@/components/overview-polling";
import { Heading, Panel, value, type Query } from "@/components/views";
import { overviewSnapshot, rangePreset } from "@/lib/overview-snapshot";
import { date, display, money, number, percent, timestamp } from "@/lib/format";

const priceSources = {
  request_snapshot: "Request-time price snapshots",
  rollup_estimate: "Rollup-time estimates",
  mixed: "Request-time snapshots and rollup-time estimates",
  unavailable: "Unavailable",
};

export default async function Overview({ searchParams }: { searchParams: Promise<Query> }) {
  const range = rangePreset(value(await searchParams, "range"));
  const [overview, requests, cost, models, tiers, cache, deployments] = await overviewSnapshot(range);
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
  const pollSeconds = Number(process.env.DASHBOARD_POLL_SECONDS);
  const pollInterval = Number.isInteger(pollSeconds) && pollSeconds >= 30 && pollSeconds <= 2147483
    ? pollSeconds : 30;
  return <div className="stack">
    <OverviewPolling intervalMs={pollInterval * 1000} />
    <Heading title="Overview"><p className="muted">{date(overview.window.start)} to {date(overview.window.end)} UTC</p>
      <p className="muted">{overview.rollup_completed_at ? `Data as of ${timestamp(overview.rollup_completed_at)} UTC` : "Awaiting the first rollup"}</p>
      <nav className="actions ranges" aria-label="Time range">{[["24h", "24 hours"], ["7d", "7 days"], ["30d", "30 days"]].map(([key, title]) =>
        <Link key={key} aria-current={range === key ? "true" : undefined} href={`/?range=${key}`}>{title}</Link>
      )}</nav>
    </Heading>
    {overview.demo_tenants_present && <p className="notice" role="status">Demo tenants are present. This view may include synthetic traffic.</p>}
    <div className="metrics-grid">{cards.map(([label, formatted, key]) => {
      const delta = overview.delta_percent[key];
      return <section className="panel metric" key={key}>
        <h2>{label}</h2><strong>{formatted}</strong>
        <p>{delta == null ? "Change unavailable" : `${delta > 0 ? "+" : ""}${percent(delta, 1)} vs. prior period`}</p>
        {key === "savings_percent" && <details>
          <summary>Savings details</summary>
          <small>Notional baseline {money(metrics.baseline_cost)}</small>
          <small>Baseline coverage {percent(metrics.baseline_coverage)} ({number((metrics.baseline_snapshot_requests ?? 0) + (metrics.baseline_estimated_requests ?? 0))} of {number(metrics.requests)} requests)</small>
          <small>Price source {priceSources[metrics.baseline_price_source ?? "unavailable"]}</small>
        </details>}
      </section>;
    })}</div>
    <Panel title="Provider health"><div className="health-strip">
      {deployments.length ? deployments.map((row, index) => <span key={index}>
        <strong>{display(row.provider)} / {display(row.id)}</strong> · {row.disabled || row.enabled === false ? "Disabled" : row.available === false ? "Unavailable" : display(row.circuit_state ?? row.circuit ?? "Available")}
      </span>) : <p className="empty">No deployments configured.</p>}
    </div></Panel>
    <div className="grid-two">
      {([["Requests over time", requests, "requests"], ["Cost over time", cost, "USD"]] as const).map(([title, series, unit]) =>
        <Panel title={title} key={title}><Chart title={title} unit={unit} range={series.window} points={series.data.map((point) => ({
          label: date(point.time), value: point.value == null ? null : Number(point.value),
        }))} /></Panel>)}
    </div>
    <div className="grid-three">{spread.map(([title, distribution]) => <Panel title={title} key={title}>
      <Chart title={title} mode="bar" unit="requests" range={distribution.window} points={distribution.data.map((row) => ({ label: row.group, value: row.metrics.requests ?? 0 }))} />
      {distribution.has_more && <p className="muted">Showing the first 12 groups.</p>}
    </Panel>)}</div>
  </div>;
}
