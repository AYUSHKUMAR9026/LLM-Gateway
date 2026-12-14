import "server-only";
import createClient from "openapi-fetch";
import { cache } from "react";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { sessionCookie } from "./cookies";
import type { paths } from "./openapi";

export class GatewayError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

export function gateway(token?: string, reason?: string) {
  return createClient<paths>({
    baseUrl: process.env.GATEWAY_URL ?? "http://127.0.0.1:8000",
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(reason ? { "X-Admin-Reason": reason } : {}),
    },
    fetch: async (request) => {
      try {
        return await fetch(request, {
          cache: "no-store", redirect: "error", signal: AbortSignal.timeout(10000),
        });
      } catch {
        throw new GatewayError(502, "The gateway is unavailable. Try again shortly.");
      }
    },
  });
}

export async function adminGateway() {
  const token = (await cookies()).get(sessionCookie)?.value;
  if (!token) redirect("/login");
  return gateway(token);
}

export async function unwrap<T>(operation: Promise<{ data?: T; response: Response }>): Promise<T> {
  const result = await operation;
  if (result.response.status === 401) redirect("/login?expired=1");
  return successful(result);
}

export function successful<T>(result: { data?: T; response: Response }): T {
  if (result.data !== undefined) return result.data;
  const status = result.response.status;
  const message = ({
    400: "The gateway rejected these values. Check the form and try again.",
    401: "Your session has expired. Sign in again.",
    403: "You do not have permission for this action.",
    404: "This record could not be found.",
    409: "These values conflict with an existing record or policy.",
    422: "The gateway rejected these values. Check the form and try again.",
    429: "Too many attempts. Wait before trying again.",
  } as Record<number, string>)[status] ?? "The gateway could not complete the operation.";
  throw new GatewayError(status, message);
}

export const adminIdentity = cache(async () => {
  const client = await adminGateway();
  return unwrap(client.GET("/auth/admin/me"));
});
