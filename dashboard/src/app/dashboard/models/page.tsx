import { CustomerModels } from "@/components/customer-models";
import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function Models() {
  const client = await customerGateway();
  const [models, settings, connections, cache] = await Promise.all([
    customerData(client.GET("/customer/models")), customerData(client.GET("/customer/settings")),
    customerData(client.GET("/customer/providers")), customerData(client.GET("/customer/cache/status")),
  ]);
  const status = process.env.DASHBOARD_BYOK_MODE === "demo" ? "mock_verified" : "verified";
  const enabled = connections.filter(connection => connection.enabled && !connection.platform_disabled);
  const verified = enabled.filter(connection => connection.status === status);
  const emptyReason = !connections.length ? "Connect a provider to discover compatible models."
    : !enabled.length ? "Enable a provider connection that is allowed by platform policy."
    : !verified.length ? "Test an enabled connection in the current mode. Demo verification is only valid in demo mode. Check provider connection errors."
    : verified.every(connection => !connection.discovered_models.length) ? "Verified credentials have no compatible registry models. Test the connection again to refresh discovery and check provider model access."
    : "Discovered models are unavailable in the current registry or restricted by workspace or platform policy. Test the connection again.";
  const stale = settings.allowed_models.filter(name => !models.some(model => model.name === name));
  return <><h1>Models and optimization</h1><CustomerModels key={models.map(model => model.name).join(",")} models={models} settings={settings} emptyReason={emptyReason} stale={stale} embeddingAvailable={Boolean(cache.embedding_available)} semanticEnabled={Boolean(cache.semantic_serving_enabled)} /></>;
}
