import Link from "next/link";
import { ActionForm } from "@/components/action-form";
import { adminGateway, unwrap } from "@/lib/gateway";

export default async function Customers({ searchParams }: { searchParams: Promise<{ search?: string; offset?: string }> }) {
  const { search, offset } = await searchParams;
  const client = await adminGateway();
  const [page, summary] = await Promise.all([
    unwrap(client.GET("/admin/customers", { params: { query: { search, offset: Number(offset) || 0 } } })),
    unwrap(client.GET("/admin/customers/summary")),
  ]);
  return <div className="stack"><h1>Registered customers</h1>
    <div className="metrics-grid">{[
      ["Registered", summary.registered], ["Active", summary.active], ["Suspended", summary.suspended],
      ["New (30 days)", summary.registrations_last_30_days],
    ].map(([label, value]) => <section className="panel metric" key={label}><h2>{label}</h2><strong>{value}</strong></section>)}</div>
    <section className="panel stack"><h2>Accounted usage by credential ownership</h2><p className="muted">Customer provider costs are estimates of charges incurred on their own provider accounts.</p>
      <div className="table-wrap"><table><thead><tr><th>Ownership mode</th><th>Tenants</th><th>Requests</th><th>Accounted cost</th><th>Estimated savings</th></tr></thead><tbody>
        {Object.entries(summary.tenants_by_mode).map(([mode, count]) => <tr key={mode}><td>{mode}</td><td>{count}</td><td>{summary.requests_by_mode[mode] ?? 0}</td><td>{summary.accounted_cost_by_mode[mode] ?? "0"}</td><td>{summary.estimated_savings_by_mode[mode] ?? "0"}</td></tr>)}
      </tbody></table></div>
    </section>
    <section className="panel stack"><h2>Provider activity</h2><div className="table-wrap"><table>
      <thead><tr><th>Provider</th><th>Enabled connections</th><th>Accounted requests</th><th>Request failure rate</th></tr></thead>
      <tbody>{Array.from(new Set([...Object.keys(summary.connections_by_provider), ...Object.keys(summary.requests_by_provider)])).map(provider => {
        const requests = summary.requests_by_provider[provider] ?? 0;
        return <tr key={provider}><td>{provider}</td><td>{summary.connections_by_provider[provider] ?? 0}</td><td>{requests}</td><td>{requests ? `${((summary.failures_by_provider[provider] ?? 0) / requests * 100).toFixed(1)}%` : "—"}</td></tr>;
      })}</tbody></table></div>
      <small>Failure rates use completed request rollups. Individual failed attempts are available in request history.</small>
    </section>
    <form className="panel filters"><label>Search customers<input name="search" defaultValue={search} /></label><button>Search</button></form>
    <section className="panel stack"><h2>{page.total} customers</h2>
      {page.data.length === 0 ? <p className="empty">No registered customers.</p> : <div className="table-wrap"><table><thead><tr><th>Customer</th><th>Workspace</th><th>Email verified</th><th>Status</th><th>Created</th><th>Control</th></tr></thead>
        <tbody>{page.data.map(row => <tr key={row.id}><td>{row.full_name}<br />{row.email}</td><td><Link href={`/tenants/${row.tenant_id}`}>{row.workspace}</Link><br /><Link href={`/customers/${row.tenant_id}`}>Provider connections</Link></td>
          <td>{row.email_verified_at ? "Verified" : "Pending"}</td><td>{row.status}</td><td>{row.created_at}</td><td><ActionForm action="customerStatus" compact label={row.status === "active" ? "Suspend" : "Reactivate"} fixed={{ id: row.id, status: row.status === "active" ? "suspended" : "active" }} confirm="Change this customer's access?" /></td></tr>)}</tbody></table></div>}
      {page.offset + page.limit < page.total && <Link href={`/customers?offset=${page.offset + page.limit}&search=${encodeURIComponent(search ?? "")}`}>Next page</Link>}
    </section></div>;
}
