import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { customerSessionCookie } from "@/lib/cookies";
import type { components } from "@/lib/openapi";
import { CustomerAuthForm } from "@/components/customer-auth-form";

export default async function Dashboard() {
  const token = (await cookies()).get(customerSessionCookie)?.value;
  if (!token) redirect("/customer-login");
  const response = await fetch(new URL("/auth/customer/me", process.env.GATEWAY_URL ?? "http://127.0.0.1:8000"), {
    headers: { Cookie: `${customerSessionCookie}=${token}` }, cache: "no-store",
    redirect: "error", signal: AbortSignal.timeout(10000),
  });
  if (response.status === 401) redirect("/customer-login");
  if (!response.ok) throw new Error("Unable to load workspace.");
  const identity: components["schemas"]["CustomerPrincipal"] = await response.json();
  return <main className="workspace stack">
    <p className="brand">LLM Gateway</p><h1>Welcome, {identity.full_name}</h1>
    <section className="panel stack"><h2>Your workspace</h2><p>{identity.email}</p>
      <p>Workspace ID {identity.tenant_id}</p>
      <p>Provider connections are not yet enabled.</p>
      <CustomerAuthForm action="logout" />
    </section>
  </main>;
}
