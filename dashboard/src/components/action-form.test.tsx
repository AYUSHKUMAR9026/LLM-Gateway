import { fireEvent, render, screen, waitFor, cleanup } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { ActionForm, CopyOnce } from "./action-form";
import { Empty } from "./views";
import { hourRange, money, percent } from "@/lib/format";
import { mutate } from "@/lib/mutate";

vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn(), push: vi.fn() }) }));
vi.mock("@/lib/mutate", () => ({ mutate: vi.fn() }));

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () { this.setAttribute("open", ""); };
  HTMLDialogElement.prototype.close = function () { this.removeAttribute("open"); };
});
afterEach(() => { cleanup(); vi.clearAllMocks(); });

describe("admin forms", () => {
  it("requires a confirmation reason and supports cancellation", async () => {
    const user = userEvent.setup();
    render(<ActionForm action="revoke" label="Revoke key" fixed={{ id: "4d7efda2-e992-44df-9e82-0d218fb012cf" }} confirm="Revoke this key?" />);
    await user.click(screen.getByRole("button", { name: "Revoke key" }));
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(screen.getByRole("alert").textContent).toBe("Enter a reason.");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(vi.mocked(mutate)).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Revoke key" }));
    fireEvent.change(screen.getByLabelText("Reason"), { target: { value: "Rotate application key" } });
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(vi.mocked(mutate)).toHaveBeenCalledWith("/api/admin/revoke", expect.objectContaining({ reason: "Rotate application key" }));
  });

  it("reports validation and mutation failures", async () => {
    vi.mocked(mutate).mockRejectedValueOnce(new Error("The slug is already taken."));
    const { container } = render(<ActionForm action="tenant" label="Create tenant" fields={[
      { name: "name", label: "Tenant name" }, { name: "slug", label: "Slug" },
    ]} />);
    const form = container.querySelector("form")!;
    fireEvent.change(screen.getByLabelText("Tenant name"), { target: { value: "Support" } });
    fireEvent.change(screen.getByLabelText("Slug"), { target: { value: "bad_slug" } });
    fireEvent.submit(form);
    expect(screen.getByRole("alert").textContent).toMatch(/lowercase/);
    fireEvent.change(screen.getByLabelText("Slug"), { target: { value: "support" } });
    fireEvent.submit(form);
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("The slug is already taken."));
  });

  it("hides the one-time key after copying", async () => {
    const user = userEvent.setup();
    const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
    const close = vi.fn();
    render(<CopyOnce secret="test-raw-tenant-key" onClose={close} />);
    await user.click(screen.getByRole("button", { name: "Copy key" }));
    expect(write).toHaveBeenCalledWith("test-raw-tenant-key");
    expect(screen.queryByText("test-raw-tenant-key")).toBeNull();
    expect(screen.getByRole("status").textContent).toBe("Key copied.");
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(close).toHaveBeenCalledOnce();
  });
});

it("renders empty results and formats missing and negative metrics", () => {
  render(<Empty />);
  expect(screen.getByText("No records found.")).toBeTruthy();
  expect(percent(-.1)).toBe("-10%");
  expect(money(null)).toBe("—");
  expect(hourRange("7d", Date.parse("2026-01-08T13:09:00Z"))).toEqual({
    from: "2026-01-01T13:00:00.000Z", to: "2026-01-08T13:00:00.000Z", interval: "day",
  });
});
