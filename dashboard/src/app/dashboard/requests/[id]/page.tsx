import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function RequestDetail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const client = await customerGateway();
  const detail = await customerData(client.GET("/customer/requests/{identity}", { params: { path: { identity: id } } }));
  return <><h1>Request details</h1><section className="panel stack"><dl className="facts">
    {Object.entries(detail).filter(([, value]) => typeof value !== "object").map(([name, value]) => <div key={name}><dt>{name.replaceAll("_", " ")}</dt><dd>{String(value)}</dd></div>)}
  </dl></section><section className="panel stack"><h2>Execution attempts</h2><pre>{JSON.stringify(detail.attempts, null, 2)}</pre></section></>;
}
