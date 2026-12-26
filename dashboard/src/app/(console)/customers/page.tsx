import Link from "next/link";
import { ActionForm } from "@/components/action-form";
import { adminGateway, unwrap } from "@/lib/gateway";

export default async function Customers({ searchParams }: { searchParams: Promise<{ search?: string; offset?: string }> }) {
  const { search, offset } = await searchParams;
  const client = await adminGateway();
  const page = await unwrap(client.GET("/admin/customers", { params: { query: { search, offset: Number(offset) || 0 } } }));
  return <div className="stack"><h1>Registered customers</h1>
    <form className="panel filters"><label>Search customers<input name="search" defaultValue={search} /></label><button>Search</button></form>
    <section className="panel stack"><h2>{page.total} customers</h2>
      {page.data.length === 0 ? <p className="empty">No registered customers.</p> : <div className="table-wrap"><table><thead><tr><th>Customer</th><th>Workspace</th><th>Email verified</th><th>Status</th><th>Created</th><th>Control</th></tr></thead>
        <tbody>{page.data.map(row => <tr key={row.id}><td>{row.full_name}<br />{row.email}</td><td><Link href={`/tenants/${row.tenant_id}`}>{row.workspace}</Link><br /><Link href={`/customers/${row.tenant_id}`}>Provider connections</Link></td>
          <td>{row.email_verified_at ? "Verified" : "Pending"}</td><td>{row.status}</td><td>{row.created_at}</td><td><ActionForm action="customerStatus" compact label={row.status === "active" ? "Suspend" : "Reactivate"} fixed={{ id: row.id, status: row.status === "active" ? "suspended" : "active" }} confirm="Change this customer's access?" /></td></tr>)}</tbody></table></div>}
      {page.offset + page.limit < page.total && <Link href={`/customers?offset=${page.offset + page.limit}&search=${encodeURIComponent(search ?? "")}`}>Next page</Link>}
    </section></div>;
}
