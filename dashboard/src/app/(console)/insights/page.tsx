import { Chart } from "@/components/chart";
import { DataDetails, Heading, Panel } from "@/components/views";
import { date, hourRange, money, number, percent } from "@/lib/format";
import { adminGateway, unwrap } from "@/lib/gateway";

export default async function Insights() {
  const { interval, ...query } = hourRange("30d");
  const client = await adminGateway();
  const [overview, cache, freshness, routing, quality, qualityTrend, tiers, cacheMix] = await Promise.all([
    unwrap(client.GET("/admin/overview", { params: { query } })),
    unwrap(client.GET("/admin/cache/stats", { params: { query } })),
    unwrap(client.GET("/admin/cache/freshness/stats")),
    unwrap(client.GET("/admin/routing/stats")),
    unwrap(client.GET("/admin/quality/stats")),
    unwrap(client.GET("/admin/timeseries", { params: { query: { ...query, interval, metric: "quality_pass_rate" } } })),
    unwrap(client.GET("/admin/distribution", { params: { query: { ...query, by: "tier" } } })),
    unwrap(client.GET("/admin/distribution", { params: { query: { ...query, by: "cache_status" } } })),
  ]);
  const runtime = cache.process;
  const semantic = runtime && typeof runtime === "object" && "semantic" in runtime ? runtime.semantic : null;
  const eligible = overview.current.cache_eligible ?? 0;
  const hitsByType = cacheMix.data.filter(({ group }) => ["exact_hit", "semantic_hit"].includes(group));
  return <div className="stack">
    <Heading title="Insights"><p className="muted">{date(overview.window.start)} to {date(overview.window.end)} UTC</p></Heading>
    <div className="grid-three">
      <Panel title="Cache">
        <p>Eligible hit rate <strong>{percent(overview.current.cache_hit_rate)}</strong></p>
        {eligible > 0 && hitsByType.map(({ group, metrics }) => <p key={group}>
          {group === "exact_hit" ? "Exact hit rate" : "Semantic hit rate"} <strong>{percent((metrics.requests ?? 0) / eligible)}</strong>
        </p>)}
        <p>Cache savings <strong>{money(overview.current.cache_saved_cost)}</strong></p>
        <Chart title="Cache outcomes" unit="requests" mode="bar" range={cacheMix.window} points={cacheMix.data.map((item) => ({ label: item.group, value: item.metrics.requests ?? 0 }))} />
        <p className="muted">Semantic caching is experimental and depends on gateway configuration.</p>
        <details><summary>Freshness and semantic cache diagnostics</summary>
          <DataDetails value={{ freshness, semantic: cache.semantic_storage, experimental_status: semantic, shadow: cache.shadow, skips_by_reason: cache.skips_by_reason }} />
        </details>
      </Panel>
      <Panel title="Routing">
        <Chart title="Tier distribution" unit="requests" mode="bar" range={tiers.window} points={tiers.data.map((item) => ({ label: item.group, value: item.metrics.requests ?? 0 }))} />
        <p>Shadow agreement <strong>{percent(typeof routing.shadow_agreement_rate === "number" ? routing.shadow_agreement_rate : null)}</strong></p>
        <details><summary>Shadow agreement and routing diagnostics</summary><DataDetails value={routing} /></details>
      </Panel>
      <Panel title="Quality">
        <p>Escalation rate <strong>{percent(overview.current.escalation_rate)}</strong></p>
        <p>Evaluated requests <strong>{number(overview.current.quality_evaluated)}</strong></p>
        <Chart title="Quality pass rate" unit="%" range={qualityTrend.window} points={qualityTrend.data.map((item) => ({
          label: date(item.time), value: item.value == null ? null : Number(item.value) * 100,
        }))} />
        <details><summary>Failed checks and judge usage</summary>
          <DataDetails value={{ failed_checks: quality.failed_checks, judge_usage: quality.judge_usage }} />
        </details>
      </Panel>
    </div>
  </div>;
}
