import { test, expect } from "@playwright/test";
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";

test("capture main console pages", async ({ page }) => {
  test.skip(process.env.DASHBOARD_SCREENSHOTS !== "1", "Capture is only needed for documentation.");
  const username = process.env.DASHBOARD_E2E_USERNAME;
  const password = process.env.DASHBOARD_E2E_PASSWORD;
  if (!username || !password) throw new Error("Run the Compose fixture script.");
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview", exact: true })).toBeVisible();
  const directory = resolve(process.cwd(), "../docs/images");
  await mkdir(directory, { recursive: true });
  for (const [slug, title] of [
    ["overview", "Overview"], ["tenants", "Tenants"], ["models", "Models and Providers"],
    ["insights", "Insights"], ["requests", "Requests"], ["audit", "Audit"], ["system", "System"], ["account", "Account"],
  ]) {
    await page.goto(slug === "overview" ? "/" : `/${slug}`);
    await expect(page.getByRole("heading", { name: title, exact: true })).toBeVisible();
    if (slug === "overview") await page.getByText("Savings details", { exact: true }).click();
    await page.screenshot({ path: resolve(directory, `dashboard-${slug}.png`), fullPage: true });
  }
});
