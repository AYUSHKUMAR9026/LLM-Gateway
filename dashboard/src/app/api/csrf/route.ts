import { randomBytes } from "node:crypto";
import { NextRequest, NextResponse } from "next/server";
import { csrfCookie } from "@/lib/cookies";
import { privateCookie } from "@/lib/security";

export function GET(request: NextRequest) {
  const previous = request.cookies.get(csrfCookie)?.value;
  const token = previous && /^[a-f0-9]{64}$/.test(previous) ? previous : randomBytes(32).toString("hex");
  const response = NextResponse.json({ token }, { headers: { "Cache-Control": "no-store" } });
  response.cookies.set(csrfCookie, token, privateCookie());
  return response;
}
