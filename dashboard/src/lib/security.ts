import { timingSafeEqual } from "node:crypto";
import { csrfCookie } from "./cookies";
import type { NextRequest } from "next/server";

export function validCsrf(origin: string | null, expected: string, cookie?: string, header?: string | null) {
  return origin === expected &&
    typeof cookie === "string" && typeof header === "string" &&
    /^[a-f0-9]{64}$/.test(cookie) && /^[a-f0-9]{64}$/.test(header) &&
    timingSafeEqual(Buffer.from(cookie), Buffer.from(header));
}

export function trustedMutation(request: NextRequest) {
  const configured = process.env.DASHBOARD_ORIGIN ?? "http://localhost:3100";
  return validCsrf(request.headers.get("origin"), new URL(configured).origin,
    request.cookies.get(csrfCookie)?.value, request.headers.get("x-csrf-token"));
}

export function privateCookie() {
  return {
    httpOnly: true,
    secure: process.env.NODE_ENV === "production",
    sameSite: "strict" as const,
    path: "/",
  };
}
