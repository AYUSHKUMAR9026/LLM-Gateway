import { NextRequest, NextResponse } from "next/server";
import { customerSessionCookie } from "@/lib/cookies";
import { trustedMutation } from "@/lib/security";

const actions = new Set(["register", "login", "logout", "verify-email", "forgot-password", "reset-password", "resend-verification", "change-password", "profile", "deletion-request", "revoke-session"]);

export async function POST(request: NextRequest, { params }: { params: Promise<{ action: string }> }) {
  if (!trustedMutation(request)) return NextResponse.json({ message: "Request verification failed." }, { status: 403 });
  const { action } = await params;
  if (!actions.has(action)) return NextResponse.json({ message: "Action not found." }, { status: 404 });
  try {
    const cookie = request.cookies.get(customerSessionCookie)?.value;
    const body = await request.text();
    let endpoint = action;
    let method = action === "profile" ? "PATCH" : "POST";
    if (action === "revoke-session") {
      const { id } = JSON.parse(body);
      if (typeof id !== "string" || !/^[0-9a-f-]{36}$/i.test(id)) return NextResponse.json({ message: "Invalid session." }, { status: 400 });
      endpoint = `sessions/${id}`; method = "DELETE";
    }
    const upstream = await fetch(new URL(`/auth/customer/${endpoint}`, process.env.GATEWAY_URL ?? "http://127.0.0.1:8000"), {
      method, cache: "no-store", redirect: "error", signal: AbortSignal.timeout(15000),
      headers: {
        "Content-Type": "application/json",
        Origin: new URL(process.env.DASHBOARD_ORIGIN ?? "http://localhost:3100").origin,
        ...(cookie ? { Cookie: `${customerSessionCookie}=${cookie}` } : {}),
      },
      ...(method !== "DELETE" ? { body } : {}),
    });
    const response = NextResponse.json(upstream.ok ? { success: true } : {
      message: ({ 400: "Check the submitted values.", 401: "Invalid credentials or token.", 403: "This action is unavailable.", 429: "Too many attempts. Try again later." } as Record<number, string>)[upstream.status] ?? "Unable to complete this action.",
    }, { status: upstream.status });
    const setCookie = upstream.headers.get("set-cookie");
    if (setCookie) response.headers.set("Set-Cookie", setCookie);
    return response;
  } catch {
    return NextResponse.json({ message: "The gateway is unavailable." }, { status: 502 });
  }
}
