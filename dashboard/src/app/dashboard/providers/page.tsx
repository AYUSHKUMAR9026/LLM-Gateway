import { ProviderConnections } from "@/components/customer-providers";
import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function Providers() {
  const client = await customerGateway();
  const connections = await customerData(client.GET("/customer/providers"));
  return <><h1>Provider connections</h1><p className="muted">Connect credentials from your own provider account. Verification checks model availability.</p>
    <ProviderConnections connections={connections} real={process.env.DASHBOARD_BYOK_MODE !== "demo"} /></>;
}
