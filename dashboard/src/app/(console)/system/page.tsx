import { DataDetails, Heading, Panel } from "@/components/views";
import { adminGateway, unwrap } from "@/lib/gateway";
import { timestamp } from "@/lib/format";

function link(env: string | undefined, fallback: string) {
  const url = new URL(env ?? fallback);
  return ["http:", "https:"].includes(url.protocol) && !url.username && !url.password ? url.href : fallback;
}

export default async function System() {
  const client = await adminGateway();
  const [health, routing, calibration, overview] = await Promise.all([
    unwrap(client.GET("/healthz")), unwrap(client.GET("/admin/routing/config")),
    unwrap(client.GET("/admin/cache/calibration")), unwrap(client.GET("/admin/overview")),
  ]);
  return <div className="stack"><Heading title="System" /><div className="grid-two">
    <Panel title="Versions and flags"><DataDetails value={{
      gateway: health, routing, cache_guard_version: calibration.guard_version, cache_guard_profile: calibration.guard_profile,
    }} /></Panel>
    <Panel title="Rollups"><p>{overview.window.freshness}</p><p>Source {overview.window.source}</p>
      <p className="muted">{overview.rollup_completed_at ? `Data as of ${timestamp(overview.rollup_completed_at)} UTC` : "Awaiting the first rollup"}</p></Panel>
    <Panel title="Observability"><div className="actions">
      <a className="button secondary" href={link(process.env.DASHBOARD_PROMETHEUS_URL, "http://localhost:9090")}>Open Prometheus</a>
      <a className="button secondary" href={link(process.env.DASHBOARD_GRAFANA_URL, "http://localhost:3000")}>Open Grafana</a>
    </div></Panel>
  </div></div>;
}
