import Link from "next/link";
import { Heading, Panel, Table, value, withQuery, type Query } from "@/components/views";
import { ActionForm } from "@/components/action-form";
import { date } from "@/lib/format";
import { adminGateway, unwrap } from "@/lib/gateway";

export default async function Tenants({ searchParams }: { searchParams: Promise<Query> }) {
  const query = await searchParams;
  const search = value(query, "search")?.trim().toLowerCase();
  const status = value(query, "status");
  const rawOffset = Number(value(query, "offset"));
  const offset = Number.isSafeInteger(rawOffset) && rawOffset > 0 ? rawOffset : 0;
  const limit = 100;
  const client = await adminGateway();
  const page = await unwrap(client.GET("/admin/tenants", { params: { query: { offset, limit } } }));
  const rows = page.data.filter((row) => (!status || row.status === status) &&
    (!search || `${row.name} ${row.slug}`.toLowerCase().includes(search)));
  return <div className="stack"><Heading title="Tenants" />
    <Panel title="Tenant directory">
      <form className="filters" action="/tenants">
        <label>Name or slug<input name="search" defaultValue={search} /></label>
        <label>Status<select name="status" defaultValue={status}>
          <option value="">All statuses</option><option value="active">Active</option><option value="suspended">Suspended</option>
        </select></label>
        <div className="actions"><button>Apply filters</button><Link href="/tenants">Clear</Link></div>
      </form>
      <p className="muted">Filters apply to the current page of tenants.</p>
      <Table caption="Tenants" columns={["Name", "Slug", "Status", "Created (UTC)"]} rows={rows.map((row) => ({
        id: row.id, cells: [<Link key={row.id} href={`/tenants/${row.id}`}>{row.name}</Link>, row.slug, row.status, date(row.created_at)],
      }))} />
      <nav className="actions" aria-label="Tenant pages">
        {offset > 0 && <Link href={withQuery("/tenants", query, { offset: String(Math.max(0, offset - limit)) })}>Previous page</Link>}
        {offset + limit < page.total && <Link href={withQuery("/tenants", query, { offset: String(offset + limit) })}>Next page</Link>}
      </nav>
    </Panel>
    <Panel title="Create tenant"><ActionForm action="tenant" label="Create tenant" fields={[
      { name: "name", label: "Tenant name", required: true }, { name: "slug", label: "Slug", required: true, help: "For example, support-team." },
    ]} /></Panel>
  </div>;
}
