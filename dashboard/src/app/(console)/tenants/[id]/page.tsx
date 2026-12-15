import Link from "next/link";
import { ActionForm, type Field } from "@/components/action-form";
import { AuditView } from "@/components/audit-view";
import { DataDetails, Facts, Heading, Panel, Table, value, type Query } from "@/components/views";
import { adminGateway, unwrap } from "@/lib/gateway";
import type { components } from "@/lib/openapi";
import { date, display, money, number } from "@/lib/format";

type Tenant = components["schemas"]["TenantView"];
type Client = Awaited<ReturnType<typeof adminGateway>>;

const tabs = [
  ["overview", "Overview"], ["keys", "API Keys"], ["limits", "Limits and Budget"],
  ["cache", "Cache"], ["routing", "Routing and Quality"], ["audit", "Audit"],
] as const;

async function Keys({ client, id }: { client: Client; id: string }) {
  const list = await unwrap(client.GET("/admin/tenants/{tenant_id}/keys", { params: { path: { tenant_id: id }, query: { limit: 100 } } }));
  return <div className="grid-two"><Panel title="API keys">
    <Table caption="Tenant API keys" columns={["Name", "Key prefix", "Status", "Action"]} rows={list.data.map((row) => ({
      id: row.id, cells: [row.name, <code key={`prefix-${row.id}`}>{row.key_prefix}••••••</code>, row.status,
        row.status === "active" ? <ActionForm key={row.id} action="revoke" fixed={{ id: row.id }} label="Revoke key" compact
          confirm={`Revoke the API key “${row.name}”? It will immediately lose access.`} /> : "Revoked"],
    }))} />
    {list.total > list.data.length && <p className="muted">Showing the first {list.data.length} keys.</p>}
  </Panel><Panel title="Create API key"><ActionForm action="key" label="Create key" fixed={{ id }} fields={[
    { name: "name", label: "Key name", required: true },
  ]} /></Panel></div>;
}

async function Limits({ client, id }: { client: Client; id: string }) {
  const [limits, budget] = await Promise.all([
    unwrap(client.GET("/admin/tenants/{identity}/rate-limits", { params: { path: { identity: id } } })),
    unwrap(client.GET("/admin/tenants/{identity}/budget", { params: { path: { identity: id } } })),
  ]);
  const settings = budget.settings && typeof budget.settings === "object" ? budget.settings as Record<string, unknown> : budget;
  const thresholds = settings.warn_thresholds;
  return <div className="grid-two"><Panel title="Rate limits">
    <ActionForm action="limits" label="Save rate limits" fixed={{ id }} fields={[
      { name: "rpm_limit", label: "Requests per minute", value: limits.rpm_limit, help: "Leave blank to inherit the default." },
      { name: "tpm_limit", label: "Tokens per minute", value: limits.tpm_limit, help: "Leave blank to inherit the default." },
    ]} />
  </Panel><Panel title="Monthly budget">
    <ActionForm action="budget" label="Save budget" fixed={{ id }} fields={[
      { name: "monthly_budget", label: "Monthly budget (USD)", value: settings.monthly_budget == null ? "" : display(settings.monthly_budget) },
      { name: "enforcement", label: "Enforcement", options: ["soft", "hard"], value: display(settings.enforcement) },
      { name: "warn_thresholds", label: "Warning thresholds", value: Array.isArray(thresholds) ? thresholds.join(", ") : "", help: "Comma-separated whole percentages from 1 to 100." },
    ]} />
  </Panel><Panel title="Current budget state"><DataDetails value={budget} /></Panel></div>;
}

async function Cache({ client, tenant }: { client: Client; tenant: Tenant }) {
  const id = tenant.id;
  const [calibration, generations] = await Promise.all([
    unwrap(client.GET("/admin/cache/calibration")),
    unwrap(client.GET("/admin/cache/generations", { params: { query: { tenant_id: id } } })),
  ]);
  return <div className="grid-two">
    <Panel title="Cache policy">
      <p className="muted">Configured acceptance threshold {display(calibration.accept_threshold)}.</p>
      <ActionForm action="cache" label="Save cache settings" fixed={{ id }} fields={[
        { name: "mode", label: "Cache mode", options: ["off", "exact", "semantic", "semantic_shadow"], value: tenant.cache_mode },
        { name: "scope", label: "Cache scope", options: ["tenant", "user"], value: tenant.cache_scope },
        { name: "ttl", label: "TTL (seconds)", value: tenant.cache_ttl_seconds },
        { name: "threshold", label: "Similarity threshold", value: tenant.similarity_threshold },
        { name: "force", label: "Force threshold below calibrated floor", type: "checkbox", help: "Lower thresholds can serve incorrect responses. Requires confirmation and a reason." },
      ]} />
    </Panel>
    <Panel title="Invalidate cache">
      <ActionForm action="invalidate" label="Invalidate cache" fixed={{ id }}
        confirm="Invalidate matching cache entries? Matching requests will miss until the cache is rebuilt."
        fields={[
          { name: "scope", label: "Invalidation scope", options: ["tenant", "model", "tag", "request"] },
          { name: "model", label: "Model alias", help: "Required for model scope." },
          { name: "tag", label: "Cache tag", help: "Required for tag scope." },
          { name: "request_json", label: "Original request JSON", type: "textarea", help: "Required for request scope. Include the original model, messages and completion parameters." },
          { name: "cache_tags", label: "Original cache tags", help: "Comma-separated tags if the original request used them." },
          { name: "route_policy", label: "Original route policy", options: [["", "None"], "cost", "balanced", "quality"] },
          { name: "tier_hint", label: "Original tier hint", options: [["", "None"], "small", "medium", "powerful"] },
          { name: "cascade_control", label: "Original cascade control", options: [["", "None"], "off"] },
          { name: "scope_user_id", label: "Cache user ID", help: "Supply the original user ID for a user-scoped request." },
        ]} />
    </Panel>
    <Panel title="Cache generations"><DataDetails value={generations} /></Panel>
    <Panel title="Calibration"><DataDetails value={calibration.calibration} /></Panel>
  </div>;
}

const qualityFields: Field[] = [
  { name: "cascade_mode", label: "Cascade mode", options: [["", "Keep current"], "off", "shadow", "on"] },
  { name: "cascade_max_escalations", label: "Maximum escalations" },
  { name: "on_uncertain", label: "On uncertain", options: [["", "Keep current"], "accept", "escalate", "judge"] },
  { name: "judge_mode", label: "Judge mode", options: [["", "Keep current"], "off", "uncertain", "sampled"] },
  { name: "judge_model", label: "Judge model alias" },
  { name: "judge_sample_rate", label: "Judge sample rate" },
  { name: "judge_max_per_minute", label: "Judge calls per minute" },
  { name: "judge_timeout", label: "Judge timeout (seconds)" },
  { name: "quality_sampling_rate", label: "Quality sampling rate" },
  { name: "cascade_adaptive_bypass", label: "Adaptive bypass", options: [["", "Keep current"], ["true", "Enabled"], ["false", "Disabled"]] },
];

async function Routing({ client, tenant }: { client: Client; tenant: Tenant }) {
  const id = tenant.id;
  const quality = await unwrap(client.GET("/admin/tenants/{tenant_id}/quality", { params: { path: { tenant_id: id } } }));
  return <div className="grid-two"><Panel title="Routing policy">
    <ActionForm action="routing" label="Save routing" fixed={{ id }} fields={[
      { name: "mode", label: "Routing mode", options: ["off", "shadow", "on"], value: tenant.routing_mode },
      { name: "policy", label: "Routing policy", options: ["cost", "balanced", "quality"], value: tenant.routing_policy },
      { name: "engine", label: "Routing engine", options: ["rules", "ml"], value: tenant.routing_engine },
      { name: "default_tier", label: "Default tier", options: ["small", "medium", "powerful"], value: tenant.routing_default_tier },
    ]} />
  </Panel><Panel title="Cascade and judge">
    <p className="muted">Blank values keep existing settings.</p>
    <ActionForm action="quality" label="Save quality settings" fixed={{ id }} fields={qualityFields.map((field) => ({
      ...field, value: String(quality[field.name as keyof typeof quality] ?? ""),
    }))} />
  </Panel><Panel title="Simulate routing">
    <ActionForm action="simulate" label="Simulate" fixed={{ id }} fields={[
      { name: "message", label: "Sample prompt", type: "textarea", required: true },
      { name: "policy", label: "Policy override", options: [["", "Tenant policy"], "cost", "balanced", "quality"] },
    ]} />
  </Panel></div>;
}

async function Summary({ client, tenant }: { client: Client; tenant: Tenant }) {
  const overview = await unwrap(client.GET("/admin/overview", { params: { query: { tenant_id: tenant.id } } }));
  return <Panel title="Tenant details"><Facts items={{
    "Tenant ID": tenant.id, Slug: tenant.slug, Status: tenant.status, "Allowed models": tenant.allowed_models ?? "All configured models",
    "Created (UTC)": date(tenant.created_at), "Requests in last 24 complete hours": number(overview.current.requests),
    "Cost in last 24 complete hours": money(overview.current.cost),
  }} /></Panel>;
}

export default async function TenantDetail({ params, searchParams }: { params: Promise<{ id: string }>; searchParams: Promise<Query> }) {
  const [{ id }, query] = await Promise.all([params, searchParams]);
  const tab = value(query, "tab") ?? "overview";
  const client = await adminGateway();
  const tenant = await unwrap(client.GET("/admin/tenants/{tenant_id}", { params: { path: { tenant_id: id } } }));
  const path = `/tenants/${id}`;
  return <div className="stack"><Heading title={tenant.name}><Link href="/tenants">All tenants</Link></Heading>
    <nav className="actions ranges" aria-label="Tenant sections">{tabs.map(([key, label]) =>
      <Link aria-current={tab === key ? "page" : undefined} href={`${path}?tab=${key}`} key={key}>{label}</Link>)}</nav>
    {tab === "keys" ? <Keys client={client} id={id} /> : tab === "limits" ? <Limits client={client} id={id} />
      : tab === "cache" ? <Cache client={client} tenant={tenant} /> : tab === "routing" ? <Routing client={client} tenant={tenant} />
      : tab === "audit" ? <Panel title="Tenant audit"><AuditView query={query} tenantId={id} path={path} /></Panel>
      : <Summary client={client} tenant={tenant} />}
  </div>;
}
