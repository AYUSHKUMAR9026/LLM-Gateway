import Link from "next/link";
import { CustomerCache } from "@/components/customer-cache";
import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function Cache() {
  const client = await customerGateway();
  const status = await customerData(client.GET("/customer/cache/status"));
  const rows = status.data as { exact_hits: number; semantic_hits: number; misses: number; requests: number; saved_cost: string }[];
  const row = rows[0];
  const shadow = status.shadow as { outcomes: Record<string, number>; evaluated: number; would_hits: number };
  const exact = row?.exact_hits ?? 0;
  const semantic = row?.semantic_hits ?? 0;
  return <><h1>Cache management</h1><p>Configure caching on the <Link href="/dashboard/models">Models and optimization page</Link>.</p>
    <section className="panel stack"><h2>Workspace cache</h2><dl className="facts">
      <div><dt>Mode</dt><dd>{String(status.mode)}</dd></div>
      <div><dt>Embedding model</dt><dd>{String(status.embedding_model)}</dd></div>
      <div><dt>Embedding availability</dt><dd>{status.embedding_available ? "Available" : "Unavailable"}</dd></div>
      <div><dt>Semantic serving</dt><dd>{status.semantic_serving_enabled ? "Available for customer opt-in (experimental)" : "Suspended platform-wide"}</dd></div>
      <div><dt>Vector similarity threshold</dt><dd>{String(status.similarity_threshold)}</dd></div>
      <div><dt>TTL (seconds)</dt><dd>{String(status.ttl_seconds)}</dd></div>
      <div><dt>Exact hits</dt><dd>{exact}</dd></div><div><dt>Semantic hits</dt><dd>{semantic}</dd></div>
      <div><dt>Misses</dt><dd>{row?.misses ?? 0}</dd></div>
      <div><dt>Provider calls avoided</dt><dd>{exact + semantic}</dd></div>
      <div><dt>Hit rate (all requests)</dt><dd>{row?.requests ? ((exact + semantic) / row.requests * 100).toFixed(1) : 0}%</dd></div>
      <div><dt>Accounted cache savings</dt><dd>${row?.saved_cost ?? "0"}</dd></div>
    </dl><h3>Lookup and storage diagnostics</h3><dl className="facts">{Object.entries(status.skips_by_reason as Record<string, number>).map(([reason, count]) => <div key={reason}><dt>{reason}</dt><dd>{count}</dd></div>)}</dl>
      <h3>Exact storage outcomes</h3><dl className="facts">{Object.entries(status.storage_outcomes as Record<string, number>).map(([reason, count]) => <div key={reason}><dt>{reason}</dt><dd>{count}</dd></div>)}</dl>
      <h3>Shadow evaluation</h3><dl className="facts"><div><dt>Evaluated</dt><dd>{shadow.evaluated}</dd></div><div><dt>Would hit</dt><dd>{shadow.would_hits}</dd></div>{Object.entries(shadow.outcomes).map(([reason, count]) => <div key={reason}><dt>{reason}</dt><dd>{count}</dd></div>)}</dl>
      <p>Semantic matching remains experimental. Verified arithmetic and definition equivalence use a stricter deterministic check. Other vector matches require the configured similarity threshold. Shadow mode records would-hit results while executing the provider.</p>
    </section><CustomerCache /></>;
}
