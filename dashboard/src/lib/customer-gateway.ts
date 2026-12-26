import "server-only";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import createClient from "openapi-fetch";
import { customerSessionCookie } from "./cookies";
import type { paths } from "./openapi";

export async function customerGateway() {
  const token = (await cookies()).get(customerSessionCookie)?.value;
  if (!token) redirect("/customer-login");
  return createClient<paths>({
    baseUrl: process.env.GATEWAY_URL ?? "http://127.0.0.1:8000",
    headers: { Cookie: `${customerSessionCookie}=${token}` },
    fetch: request => fetch(request, { cache: "no-store", redirect: "error", signal: AbortSignal.timeout(10000) }),
  });
}

export async function customerData<T>(operation: Promise<{ data?: T; response: Response }>): Promise<T> {
  const { data, response } = await operation;
  if (response.status === 401) redirect("/customer-login");
  if (!response.ok || data === undefined) throw new Error("Unable to load your workspace.");
  return data;
}
