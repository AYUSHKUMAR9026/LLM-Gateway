import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function RequestDetail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const client = await customerGateway();
  const detail = await customerData(client.GET("/customer/requests/{identity}", { params: { path: { identity: id } } }));
  return <><h1>Request details</h1><section className="panel stack"><dl className="facts">
    {Object.entries(detail).filter(([, value]) => typeof value !== "object").map(([name, value]) => <div key={name}><dt>{name.replaceAll("_", " ")}</dt><dd>{String(value)}</dd></div>)}
  </dl></section><section className="panel stack"><h2>Execution diagnostics</h2><dl className="facts">{Object.entries(detail.execution_diagnostics ?? {}).filter(([key]) => key !== "attempts").map(([key, value]) => <div key={key}><dt>{key.replaceAll("_", " ")}</dt><dd>{String(value ?? "?")}</dd></div>)}</dl><h3>Routing reasons</h3><p>{detail.route_reasons?.join(", ") || "?"}</p><h2>Execution attempts</h2><div className="table-wrap"><table><thead><tr><th>Attempt</th><th>Provider/model</th><th>Status</th><th>HTTP</th><th>Duration</th><th>Backoff</th></tr></thead><tbody>{detail.attempts.map(attempt => <tr key={attempt.id}><td>{attempt.attempt_number}</td><td>{attempt.provider}<br />{attempt.upstream_model}</td><td>{attempt.error_type ?? attempt.status}</td><td>{attempt.http_status ?? "?"}</td><td>{attempt.latency_ms} ms</td><td>{attempt.backoff_ms_before ?? "?"}</td></tr>)}</tbody></table></div><details><summary>Attempt timing and reasoning</summary><pre>{JSON.stringify(detail.execution_diagnostics?.attempts ?? [], null, 2)}</pre></details></section></>;
}
