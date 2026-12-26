import { CustomerModels } from "@/components/customer-models";
import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function Models() {
  const client = await customerGateway();
  const [models, settings] = await Promise.all([
    customerData(client.GET("/customer/models")), customerData(client.GET("/customer/settings")),
  ]);
  return <><h1>Models and optimization</h1><CustomerModels models={models} settings={settings} /></>;
}
