import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup } from "@testing-library/react";
import { ProviderConnections } from "./customer-providers";
import { customerMutation } from "@/lib/customer-mutate";
import type { components } from "@/lib/openapi";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn() }) }));
vi.mock("@/lib/customer-mutate", () => ({ customerMutation: vi.fn() }));
const mutation = vi.mocked(customerMutation);
const connection: components["schemas"]["ConnectionView"] = {
  id: "existing", provider: "groq", display_name: "Saved", masked_key: "••••abcd",
  status: "verified", enabled: true, platform_disabled: false, discovered_models: [],
  verified_at: null, verification_error: null, created_at: "", updated_at: "",
};

afterEach(() => { cleanup(); vi.resetAllMocks(); });

describe("provider credentials", () => {
  it("starts every field empty, masks keys, and avoids login form names", () => {
    render(<ProviderConnections connections={[connection]} real />);
    const fields = screen.getAllByLabelText(/Connection name|Provider API key|New provider key/i);
    expect(fields).toHaveLength(7);
    expect(new Set(fields.map(field => field.getAttribute("name"))).size).toBe(7);
    for (const field of fields as HTMLInputElement[]) {
      expect(field.value).toBe("");
      expect(field.closest("form")).toBeNull();
      if (field.type === "password") expect(field.autocomplete).toBe("new-password");
      else expect(field.autocomplete).toBe("off");
    }
    expect(screen.getByText(connection.masked_key)).toBeTruthy();
  });

  it("rejects a silent autofill and login-like password, then clears saved and replaced secrets", async () => {
    mutation.mockResolvedValue(new Response(null, { status: 200 }));
    render(<ProviderConnections connections={[connection]} real />);
    const group = screen.getAllByRole("group", { name: "New provider connection" })[1];
    const name = within(group).getByLabelText("Connection name") as HTMLInputElement;
    const key = within(group).getByLabelText("Provider API key") as HTMLInputElement;
    const save = within(group).getByRole("button", { name: "Save connection" });
    name.value = "login@example.com";
    key.value = "saved-login-password";
    fireEvent.click(save);
    expect(mutation).not.toHaveBeenCalled();
    expect(screen.getByRole("alert").textContent).toContain("autofill");
    fireEvent.change(name, { target: { value: "Groq work" } });
    fireEvent.change(key, { target: { value: "some-login-password" } });
    fireEvent.click(save);
    expect(mutation).not.toHaveBeenCalled();
    const secret = "gsk_test-provider-key";
    fireEvent.change(key, { target: { value: secret } });
    fireEvent.click(save);
    await waitFor(() => expect(key.value).toBe(""));
    expect(name.value).toBe("");
    expect(mutation).toHaveBeenCalledWith("providers", "POST", { provider: "groq", display_name: "Groq work", api_key: secret });
    const replacement = screen.getByLabelText("New provider key") as HTMLInputElement;
    fireEvent.change(replacement, { target: { value: "gsk_replacement-secret" } });
    fireEvent.click(screen.getByText("Replace key", { selector: "button" }));
    await waitFor(() => expect(replacement.value).toBe(""));
    expect(mutation).toHaveBeenLastCalledWith("providers/existing", "PATCH", { api_key: "gsk_replacement-secret" });
  });
});
