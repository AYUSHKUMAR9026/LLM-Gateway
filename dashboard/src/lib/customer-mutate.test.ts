import { afterEach, expect, it, vi } from "vitest";
import { customerMutation } from "./customer-mutate";

afterEach(() => vi.unstubAllGlobals());

it("keeps safe execution details when a playground request fails", async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(Response.json({ token: "test-csrf" }))
    .mockResolvedValueOnce(Response.json({ error: { code: "provider_quota_exceeded", message: "The upstream provider quota is exhausted." } }, {
      status: 429,
      headers: { "x-gateway-request-id": "request-id", "x-gateway-provider": "gemini", "x-gateway-upstream-status": "429", "retry-after": "30", "authorization": "secret" },
    }));
  vi.stubGlobal("fetch", fetch);
  await expect(customerMutation("playground", "POST", {})).rejects.toMatchObject({
    message: "The upstream provider quota is exhausted.",
    metadata: {
      "x-gateway-request-id": "request-id", "x-gateway-provider": "gemini", "x-gateway-upstream-status": "429",
      "retry-after": "30", http_status: "429", error_code: "provider_quota_exceeded",
    },
  });
  expect(fetch).toHaveBeenCalledTimes(2);
});
