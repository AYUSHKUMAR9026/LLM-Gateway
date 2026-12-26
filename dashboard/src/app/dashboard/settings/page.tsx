import { CustomerAccount } from "@/components/customer-account";
import { customerData, customerGateway } from "@/lib/customer-gateway";

export default async function AccountSettings() {
  const client = await customerGateway();
  const [identity, sessions] = await Promise.all([
    customerData(client.GET("/auth/customer/me")), customerData(client.GET("/auth/customer/sessions")),
  ]);
  return <><h1>Account settings</h1><CustomerAccount identity={identity} sessions={sessions} /></>;
}
