import Link from "next/link";
import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function Requests({ searchParams }: { searchParams: Promise<{ cursor?: string }> }) {
  const { cursor } = await searchParams;
  const client = await customerGateway();
  const page = await customerData(client.GET("/customer/requests", { params: { query: { cursor } } }));
  return <><h1>Request history</h1><section className="panel stack">
    {page.data.length === 0 ? <p className="empty">No request activity yet.</p> : <div className="table-wrap"><table><thead><tr><th>Request ID</th><th>Model</th><th>Provider</th><th>Status</th><th>Cost</th><th>Cache</th><th>Latency</th></tr></thead>
      <tbody>{page.data.map(row => <tr key={row.id}><td><Link href={`/dashboard/requests/${row.id}`}>{row.id}</Link></td><td>{row.requested_model}</td><td>{row.provider ?? "—"}</td><td>{row.status}</td><td>{row.cost}</td><td>{row.cache_status ?? "—"}</td><td>{row.latency_ms} ms</td></tr>)}</tbody></table></div>}
    {page.next_cursor && <Link href={`/dashboard/requests?cursor=${encodeURIComponent(page.next_cursor)}`}>Next page</Link>}
  </section></>;
}
