import { NextRequest, NextResponse } from "next/server";
import { z } from "zod";
import { loginSchema, passwordSchema, reasonSchema } from "@/lib/auth-schema";
import { sessionCookie } from "@/lib/cookies";
import { gateway, GatewayError, successful } from "@/lib/gateway";
import { privateCookie, trustedMutation } from "@/lib/security";

export async function POST(request: NextRequest, { params }: { params: Promise<{ action: string }> }) {
  if (!trustedMutation(request)) return NextResponse.json({ message: "Request verification failed. Reload and try again." }, { status: 403 });
  const { action } = await params;
  const response = NextResponse.json({ ok: true });
  const cookie = request.cookies.get(sessionCookie)?.value;
  try {
    if (action === "login") {
      const form = loginSchema.parse(await request.json());
      const userAgent = request.headers.get("user-agent")?.slice(0, 256);
      const result = await gateway().POST("/auth/admin/login", {
        body: form, headers: userAgent ? { "User-Agent": userAgent } : undefined,
      });
      if (result.response.status === 401) throw new GatewayError(401, "Username or password is incorrect.");
      const { token } = successful(result);
      response.cookies.set(sessionCookie, token, privateCookie());
      return response;
    }
    if (!cookie) throw new GatewayError(401, "Your session has expired. Sign in again.");
    if (action === "logout") {
      const result = await gateway(cookie).POST("/auth/admin/logout");
      if (result.response.status !== 401) successful(result);
    } else if (action === "change-password") {
      const raw: unknown = await request.json();
      const form = passwordSchema.extend({ reason: reasonSchema }).parse(raw);
      const { reason, ...body } = form;
      const result = await gateway(cookie, reason).POST("/auth/admin/change-password", { body });
      if (result.response.status === 401) {
        const identity = await gateway(cookie).GET("/auth/admin/me");
        if (identity.response.ok) throw new GatewayError(400, "Current password is incorrect.");
      }
      successful(result);
    } else if (action === "revoke-session") {
      const body = z.object({ id: z.uuid(), reason: reasonSchema }).parse(await request.json());
      successful(await gateway(cookie, body.reason).DELETE("/auth/admin/sessions/{session_id}", {
        params: { path: { session_id: body.id } },
      }));
      return response;
    } else {
      return NextResponse.json({ message: "Action not found." }, { status: 404 });
    }
    response.cookies.set(sessionCookie, "", { ...privateCookie(), maxAge: 0 });
    return response;
  } catch (error) {
    const status = error instanceof GatewayError ? error.status :
      error instanceof z.ZodError || error instanceof SyntaxError ? 400 : 500;
    const message = error instanceof GatewayError ? error.message :
      error instanceof z.ZodError ? error.issues[0]?.message : "Unable to complete this action.";
    return NextResponse.json({ message }, { status });
  }
}
