import { CustomerKeys } from "@/components/customer-keys";
import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function Keys() {
  const client = await customerGateway();
  const keys = await customerData(client.GET("/customer/keys"));
  return <><h1>Gateway API keys</h1><p className="muted">Use these keys to authenticate your application against the gateway.</p><CustomerKeys keys={keys.data} /></>;
}
