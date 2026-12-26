import Link from "next/link";
import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function Requests({ searchParams }: { searchParams: Promise<{ cursor?: string; model?: string; provider?: string; status?: string; cache_status?: string }> }) {
  const { cursor, model, provider, status, cache_status } = await searchParams;
  const outcome = status === "success" || status === "error" || status === "rate_limited" ? status : undefined;
  const client = await customerGateway();
  const page = await customerData(client.GET("/customer/requests", { params: { query: { cursor, model: model || undefined, provider: provider || undefined, status: outcome, cache_status: cache_status || undefined } } }));
  const next = new URLSearchParams({ model: model ?? "", provider: provider ?? "", status: status ?? "", cache_status: cache_status ?? "", cursor: page.next_cursor ?? "" });
  return <><h1>Request history</h1><form className="panel filters">
    <label>Model<input name="model" defaultValue={model} /></label>
    <label>Provider<select name="provider" defaultValue={provider ?? ""}><option value="">All</option><option>openai</option><option>gemini</option><option>groq</option></select></label>
    <label>Status<select name="status" defaultValue={status ?? ""}><option value="">All</option><option>success</option><option>error</option><option>rate_limited</option></select></label>
    <label>Cache status<input name="cache_status" defaultValue={cache_status} /></label><button>Filter</button>
  </form><section className="panel stack">
    {page.data.length === 0 ? <p className="empty">No request activity yet.</p> : <div className="table-wrap"><table><thead><tr><th>Request ID</th><th>Model</th><th>Provider / connection</th><th>Status</th><th>Cost</th><th>Cache</th><th>Latency</th></tr></thead>
      <tbody>{page.data.map(row => <tr key={row.id}><td><Link href={`/dashboard/requests/${row.id}`}>{row.id}</Link></td><td>{row.requested_model}<br />{row.resolved_model}</td><td>{row.provider ?? "—"}<br />{row.connection_display_name ?? "—"}</td><td>{row.status}</td><td>{row.cost}</td><td>{row.cache_status ?? "—"}</td><td>{row.latency_ms} ms</td></tr>)}</tbody></table></div>}
    {page.next_cursor && <Link href={`/dashboard/requests?${next.toString()}`}>Next page</Link>}
  </section></>;
}
