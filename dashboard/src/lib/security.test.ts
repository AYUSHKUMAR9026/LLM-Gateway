import { describe, expect, it } from "vitest";
import { validCsrf } from "./security";
import { passwordSchema } from "./auth-schema";

describe("dashboard session controls", () => {
  const origin = "https://dashboard.example";
  const token = "a".repeat(64);
  it("requires the configured origin and both token copies", () => {
    expect(validCsrf(origin, origin, token, token)).toBe(true);
    expect(validCsrf("https://other.example", origin, token, token)).toBe(false);
    expect(validCsrf(null, origin, token, token)).toBe(false);
    expect(validCsrf(origin, origin, undefined, token)).toBe(false);
    expect(validCsrf(origin, origin, token, "b".repeat(64))).toBe(false);
  });
  it("validates new password length without trimming the password", () => {
    expect(passwordSchema.safeParse({ current_password: "current", new_password: "short" }).success).toBe(false);
    expect(passwordSchema.parse({ current_password: "current", new_password: " a long passphrase " }).new_password).toBe(" a long passphrase ");
  });
});
