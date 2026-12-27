import { NextRequest, NextResponse } from "next/server";
import { customerSessionCookie } from "@/lib/cookies";
import { trustedMutation } from "@/lib/security";

const uuid = "[0-9a-fA-F-]{36}";
const operations = [
  ["POST", /^providers$/], ["PATCH", new RegExp(`^providers/${uuid}$`)],
  ["DELETE", new RegExp(`^providers/${uuid}$`)], ["POST", new RegExp(`^providers/${uuid}/verify$`)],
  ["POST", /^keys$/], ["POST", new RegExp(`^keys/${uuid}/revoke$`)],
  ["PUT", /^settings$/], ["POST", /^playground$/],
  ["POST", /^cache\/invalidate$/], ["GET", new RegExp(`^requests/${uuid}$`)],
] as const;

async function forward(request: NextRequest, { params }: { params: Promise<{ path: string[] }> }) {
  if (request.method !== "GET" && !trustedMutation(request)) return NextResponse.json({ message: "Request verification failed." }, { status: 403 });
  const { path } = await params;
  const route = path.join("/");
  if (!operations.some(([method, pattern]) => method === request.method && pattern.test(route))) {
    return NextResponse.json({ message: "Unknown action." }, { status: 404 });
  }
  const cookie = request.cookies.get(customerSessionCookie)?.value;
  if (!cookie) return NextResponse.json({ message: "Sign in again." }, { status: 401 });
  try {
    const upstream = await fetch(new URL(`/customer/${route}`, process.env.GATEWAY_URL ?? "http://127.0.0.1:8000"), {
      method: request.method, cache: "no-store", redirect: "error",
      signal: AbortSignal.any([request.signal, AbortSignal.timeout(70000)]),
      headers: {
        Cookie: `${customerSessionCookie}=${cookie}`,
        Origin: new URL(process.env.DASHBOARD_ORIGIN ?? "http://localhost:3100").origin,
        "Content-Type": "application/json",
      },
      ...(request.method !== "DELETE" && request.method !== "GET" ? { body: await request.text() } : {}),
    });
    const headers = new Headers({ "Cache-Control": "no-store" });
    for (const [name, value] of upstream.headers) {
      if (name === "content-type" || name === "retry-after" || name.startsWith("x-gateway-")) headers.set(name, value);
    }
    return new NextResponse(upstream.body, { status: upstream.status, headers });
  } catch {
    return NextResponse.json({ error: { message: "Gateway unavailable." } }, { status: 502 });
  }
}

export const POST = forward;
export const PUT = forward;
export const PATCH = forward;
export const DELETE = forward;

export const GET = forward;
