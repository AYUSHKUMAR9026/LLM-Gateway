import { randomBytes } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import { customerSessionCookie, sessionCookie } from "@/lib/cookies";

export function proxy(request: NextRequest) {
  const nonce = randomBytes(16).toString("base64");
  const development = process.env.NODE_ENV === "development";
  const csp = [
    "default-src 'none'", `script-src 'self' 'nonce-${nonce}' 'strict-dynamic'${development ? " 'unsafe-eval'" : ""}`,
    "style-src 'self' 'unsafe-inline'", "img-src 'self' data:", "font-src 'self'",
    "connect-src 'self'", "form-action 'self'", "base-uri 'none'", "frame-ancestors 'none'",
  ].join("; ");
  const headers = new Headers(request.headers);
  headers.set("Content-Security-Policy", csp);
  headers.set("x-nonce", nonce);
  const path = request.nextUrl.pathname;
  const publicPath = ["/login", "/welcome", "/signup", "/customer-login", "/verify-email", "/forgot-password", "/reset-password"].includes(path) || path.startsWith("/api/");
  const customerPath = path === "/dashboard" || path.startsWith("/dashboard/");
  const requiredCookie = customerPath ? customerSessionCookie : sessionCookie;
  const response = !publicPath && !request.cookies.has(requiredCookie)
    ? NextResponse.redirect(new URL(customerPath ? "/customer-login" : "/login", request.url))
    : NextResponse.next({ request: { headers } });
  response.headers.set("Content-Security-Policy", csp);
  response.headers.set("Cache-Control", "private, no-store");
  response.headers.set("X-Content-Type-Options", "nosniff");
  response.headers.set("X-Frame-Options", "DENY");
  response.headers.set("Referrer-Policy", "no-referrer");
  response.headers.set("Permissions-Policy", "camera=(), microphone=(), geolocation=()");
  if (!development) response.headers.set("Strict-Transport-Security", "max-age=31536000");
  return response;
}

export const config = { matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"] };
