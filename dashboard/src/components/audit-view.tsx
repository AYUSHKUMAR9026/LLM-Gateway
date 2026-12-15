import { BrowserRange, Filters, Pager, Table, value, type Query } from "./views";
import { adminGateway, unwrap } from "@/lib/gateway";
import { date } from "@/lib/format";

export async function AuditView({ query, tenantId, path = "/audit" }: { query: Query; tenantId?: string; path?: string }) {
  const client = await adminGateway();
  const outcome = value(query, "outcome");
  const fields = [
    { name: "actor", label: "Actor" }, { name: "action", label: "Action" },
    { name: "target_type", label: "Target type" }, { name: "target_id", label: "Target ID" },
    { name: "outcome", label: "Outcome" },
    { name: "from", label: "From (ISO 8601)" }, { name: "to", label: "To (ISO 8601)" },
    ...(!tenantId ? [{ name: "tenant_id", label: "Tenant ID" }] : []),
  ];
  const page = await unwrap(client.GET("/admin/audit", { params: { query: {
    limit: 30, cursor: value(query, "cursor"), actor: value(query, "actor"), action: value(query, "action"),
    target_type: value(query, "target_type"), target_id: value(query, "target_id"),
    outcome: outcome === "success" || outcome === "error" ? outcome : undefined, from: value(query, "from"), to: value(query, "to"), tenant_id: tenantId ?? value(query, "tenant_id"),
  } } }));
  return <>
    <Filters path={path} query={query} fields={fields} fixed={tenantId ? { tab: "audit" } : undefined} />
    <BrowserRange window={page.window} />
    <Table caption="Audit entries" columns={["Time (UTC)", "Actor", "Action", "Target", "Outcome", "Reason"]} rows={
      page.data.map((row) => ({ id: row.id, cells: [
        date(row.created_at), `${row.actor} (${row.actor_type})`, row.action,
        `${row.target_type} ${row.target_id ?? ""}`, row.outcome, row.reason,
      ] }))
    } />
    <Pager path={path} query={query} next={page.next_cursor} />
  </>;
}
