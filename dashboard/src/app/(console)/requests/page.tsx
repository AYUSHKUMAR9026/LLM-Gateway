import Link from "next/link";
import { Suspense } from "react";
import { BrowserRange, DataDetails, Filters, Heading, Pager, Panel, Table, value, withQuery, type Query } from "@/components/views";
import { RequestDrawer } from "@/components/request-drawer";
import { adminGateway, unwrap } from "@/lib/gateway";
import { date, money, number } from "@/lib/format";

const fields = Object.entries({
  tenant_id: "Tenant ID", model: "Model", provider: "Provider", tier: "Tier", status: "Status",
  cache_status: "Cache status", cascade_outcome: "Cascade outcome", route_engine: "Routing engine",
  error_type: "Error type", from: "From (ISO 8601)", to: "To (ISO 8601)", min_latency: "Minimum latency (ms)",
}).map(([name, label]) => ({ name, label, type: name === "min_latency" ? "number" : "text" }));

async function Detail({ id, returnTo }: { id: string; returnTo: string }) {
  const client = await adminGateway();
  return <RequestDrawer returnTo={returnTo}>
    <Suspense fallback={<p role="status">Loading request metadata…</p>}>
      <Metadata id={id} client={client} />
    </Suspense>
  </RequestDrawer>;
}

async function Metadata({ id, client }: { id: string; client: Awaited<ReturnType<typeof adminGateway>> }) {
  const details = await unwrap(client.GET("/admin/requests/{identity}", { params: { path: { identity: id } } }));
  const { attempts, cascade_steps, judge_calls, ...summary } = details;
  return <>
    <Panel title="Decision and timings"><DataDetails value={summary} /></Panel>
    <Panel title="Provider attempts"><DataDetails value={attempts} /></Panel>
    <Panel title="Cascade steps"><DataDetails value={cascade_steps} /></Panel>
    <Panel title="Judge calls"><DataDetails value={judge_calls} /></Panel>
  </>;
}

export default async function Requests({ searchParams }: { searchParams: Promise<Query> }) {
  const query = await searchParams;
  const client = await adminGateway();
  const minimum = value(query, "min_latency");
  const status = value(query, "status");
  const page = await unwrap(client.GET("/admin/requests", { params: { query: {
    limit: 30, cursor: value(query, "cursor"), tenant_id: value(query, "tenant_id"),
    model: value(query, "model"), provider: value(query, "provider"), tier: value(query, "tier"),
    status: status === "success" || status === "error" || status === "rate_limited" ? status : undefined, cache_status: value(query, "cache_status"),
    cascade_outcome: value(query, "cascade_outcome"), route_engine: value(query, "route_engine"),
    error_type: value(query, "error_type"), from: value(query, "from"), to: value(query, "to"), min_latency: minimum && Number.isFinite(Number(minimum)) ? Number(minimum) : undefined,
  } } }));
  const detail = value(query, "detail");
  return <div className="stack">
    <Heading title="Requests" /><Panel title="Request browser">
      <Filters path="/requests" query={query} fields={fields} />
      <BrowserRange window={page.window} />
      <Table caption="Gateway requests" columns={["Time (UTC)", "Request", "Model", "Provider", "Status", "Cache", "Latency", "Cost"]} rows={
        page.data.map((row) => ({ id: row.id, cells: [
          date(row.created_at), <Link key={row.id} href={withQuery("/requests", query, { detail: row.id })} prefetch={false} aria-label={`Open request ${row.id}`}>{row.id.slice(0, 8)}</Link>,
          row.requested_model, row.provider, `${row.http_status} ${row.status}`, row.cache_status,
          `${number(row.latency_ms)} ms`, money(row.cost),
        ] }))
      } />
      <Pager path="/requests" query={query} next={page.next_cursor} />
    </Panel>
    {detail && <Detail id={detail} returnTo={withQuery("/requests", query, { detail: null })} />}
  </div>;
}
