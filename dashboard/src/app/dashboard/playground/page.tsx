import { Playground } from "@/components/customer-playground";
import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function PlaygroundPage() {
  const client = await customerGateway();
  const [models, settings] = await Promise.all([
    customerData(client.GET("/customer/models")), customerData(client.GET("/customer/settings")),
  ]);
  return <><h1>AI playground</h1><p className="muted">Test your workspace through the gateway with a session-authorized request.</p>
    <Playground models={models} automatic={settings.routing_mode === "on"} defaultModel={settings.byok_default_model} /></>;
}
