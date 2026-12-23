import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

function credential(name: string) {
  const value = process.env[name];
  if (!value) throw new Error(`Missing ${name}. Run the Compose e2e fixture script.`);
  return value;
}

async function signIn(page: Page, password = credential("DASHBOARD_E2E_PASSWORD")) {
  await page.goto("/login");
  await page.getByLabel("Username").fill(credential("DASHBOARD_E2E_USERNAME"));
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview", exact: true })).toBeVisible();
}

async function reason(page: Page, text: string) {
  const modal = page.getByRole("dialog", { name: "Confirm action" });
  await modal.getByLabel("Reason").fill(text);
  await modal.getByRole("button", { name: "Confirm", exact: true }).click();
  await expect(modal).toBeHidden();
}

async function accessibility(page: Page) {
  const results = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  expect(results.violations).toEqual([]);
}

test("login, browser token isolation, CSRF, expired session and logout", async ({ page, context }) => {
  await page.goto("/");
  await expect(page).toHaveURL(/\/login$/);
  await page.getByLabel("Username").fill(credential("DASHBOARD_E2E_USERNAME"));
  await page.getByLabel("Password", { exact: true }).fill("deliberately incorrect password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Username or password is incorrect." })).toBeVisible();
  await signIn(page);

  const cookies = await context.cookies();
  const session = cookies.find((cookie) => cookie.name === "gateway_admin_session");
  expect(session).toMatchObject({ httpOnly: true, secure: true, sameSite: "Strict" });
  expect(await page.evaluate(() => [document.cookie, JSON.stringify(localStorage), JSON.stringify(sessionStorage)]))
    .toEqual(["", "{}", "{}"]);
  const csrfRejected = await page.request.post("/api/admin/tenant", {
    headers: { Origin: new URL(page.url()).origin }, data: { name: "Forbidden", slug: "forbidden" },
  });
  expect(csrfRejected.status()).toBe(403);
  const csrf = await page.request.get("/api/csrf");
  const badOrigin = await page.request.post("/api/admin/tenant", {
    headers: { Origin: "https://other.example", "X-CSRF-Token": (await csrf.json()).token }, data: {},
  });
  expect(badOrigin.status()).toBe(403);
  const response = await page.request.get("/");
  expect(response.headers()["content-security-policy"]).toContain("frame-ancestors 'none'");
  expect(await response.text()).not.toContain(session?.value ?? "session cookie missing");

  await context.addCookies([{
    name: "gateway_admin_session", value: "expired-test-session", url: new URL(page.url()).origin,
    httpOnly: true, secure: true, sameSite: "Strict",
  }]);
  await page.goto("/");
  await expect(page.getByRole("status").filter({ hasText: "Your session expired. Sign in to continue." })).toBeVisible();
  await signIn(page);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login$/);
  expect((await context.cookies()).find((cookie) => cookie.name === "gateway_admin_session")).toBeUndefined();
});

test("overview, directory and request browser accessibility", async ({ page }) => {
  await signIn(page);
  await expect(page.getByText("Demo tenants are present.", { exact: false })).toBeVisible();
  await expect(page.getByText(/^Data as of .* UTC$/)).toBeVisible();
  await page.getByText("Savings details", { exact: true }).click();
  await expect(page.getByText(/^Baseline coverage 100%/)).toBeVisible();
  await expect(page.getByText("Price source Request-time price snapshots", { exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Requests over time" })).toBeVisible();
  await accessibility(page);
  await page.getByRole("link", { name: "Tenants", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Tenant directory" })).toBeVisible();
  await accessibility(page);
  await page.getByRole("link", { name: "Requests", exact: true }).click();
  await page.getByLabel("Model", { exact: true }).fill("mock-echo");
  await page.getByRole("button", { name: "Apply filters" }).click();
  await expect(page.getByRole("link", { name: /^Open request/ }).first()).toBeVisible();
  await accessibility(page);
  await page.getByRole("link", { name: /^Open request/ }).first().click();
  await expect(page.getByRole("dialog", { name: "Request details" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Provider attempts" })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("insights, provider health and system status pages", async ({ page }) => {
  await signIn(page);
  await page.getByRole("navigation", { name: "Console" }).getByRole("link", { name: "Insights", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Insights", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Cache", exact: true })).toBeVisible();
  await expect(page.getByText("Cache savings", { exact: false })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Routing", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Quality", exact: true })).toBeVisible();
  await accessibility(page);

  await page.getByRole("navigation", { name: "Console" }).getByRole("link", { name: "Models and Providers", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Models and Providers", exact: true })).toBeVisible();
  await expect(page.getByRole("table", { name: "Provider deployments" })).toBeVisible();
  await expect(page.getByText("Available", { exact: true }).first()).toBeVisible();
  await accessibility(page);

  await page.getByRole("navigation", { name: "Console" }).getByRole("link", { name: "System", exact: true }).click();
  await expect(page.getByRole("heading", { name: "System", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Versions and flags", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Rollups", exact: true })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Observability", exact: true })).toBeVisible();
  await accessibility(page);
});

test("tenant changes, one-time key, cache audit and deployment actions", async ({ page }) => {
  await signIn(page);
  await page.getByRole("link", { name: "Tenants", exact: true }).click();
  const slug = `e2e-${Date.now()}`;
  await page.getByLabel("Tenant name").fill(slug);
  await page.getByLabel("Slug", { exact: true }).fill(slug);
  await page.getByRole("button", { name: "Create tenant" }).click();
  await expect(page.getByRole("heading", { name: slug })).toBeVisible();

  await page.getByRole("link", { name: "API Keys", exact: true }).click();
  await page.getByLabel("Key name").fill("browser-test");
  await page.getByRole("button", { name: "Create key" }).click();
  const keyDialog = page.getByRole("dialog", { name: "Copy your new API key" });
  await expect(keyDialog).toBeVisible();
  const rawKey = await keyDialog.locator("code").innerText();
  expect(rawKey.length).toBeGreaterThan(20);
  await keyDialog.getByRole("button", { name: "Done" }).click();
  await expect(page.getByText(rawKey, { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Revoke key" }).click();
  await reason(page, "Retire browser test key");
  await expect(page.getByRole("row", { name: /browser-test.*revoked/i })).toBeVisible();

  await page.getByRole("link", { name: "Limits and Budget" }).click();
  await page.getByLabel("Requests per minute").fill("42");
  await page.getByLabel("Tokens per minute").fill("4000");
  await page.getByRole("button", { name: "Save rate limits" }).click();
  await expect(page.getByText("Action completed.").first()).toBeVisible();
  await page.getByLabel("Monthly budget (USD)").fill("17.25");
  await page.getByLabel("Enforcement").selectOption("hard");
  await page.getByRole("button", { name: "Save budget" }).click();
  await expect(page.getByText("Action completed.").nth(1)).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Requests per minute")).toHaveValue("42");
  await expect(page.getByLabel("Enforcement")).toHaveValue("hard");

  await page.getByRole("link", { name: "Cache", exact: true }).click();
  await page.getByLabel("Cache mode").selectOption("exact");
  await page.getByRole("button", { name: "Save cache settings" }).click();
  await expect(page.getByText("Action completed.")).toBeVisible();
  await page.getByRole("button", { name: "Invalidate cache" }).click();
  await reason(page, "Verify cache generation change");
  await expect(page.getByText("Action completed.").nth(1)).toBeVisible();
  await page.getByRole("link", { name: "Routing and Quality", exact: true }).click();
  await expect(page.getByLabel("Cascade mode")).toHaveValue("off");
  await page.getByLabel("Cascade mode").selectOption("shadow");
  await page.getByRole("button", { name: "Save quality settings" }).click();
  await expect(page.getByText("Action completed.")).toBeVisible();
  await page.reload();
  await expect(page.getByLabel("Cascade mode")).toHaveValue("shadow");
  await page.getByLabel("Sample prompt").fill("Classify this synthetic example.");
  await page.getByRole("button", { name: "Simulate", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Simulation result" })).toBeVisible();
  await page.getByRole("navigation", { name: "Console" }).getByRole("link", { name: "Audit", exact: true }).click();
  const actor = credential("DASHBOARD_E2E_USERNAME");
  await page.getByLabel("Actor", { exact: true }).fill(actor);
  await page.getByRole("button", { name: "Apply filters" }).click();
  await expect(page).toHaveURL(new RegExp(`[?&]actor=${actor}(?:&|$)`));
  await expect(page.getByRole("row", { name: /Verify cache generation change/ }).filter({ hasText: actor })).toBeVisible();

  await page.getByRole("link", { name: "Tenants", exact: true }).click();
  await page.getByLabel("Name or slug").fill(slug.toUpperCase());
  await page.getByRole("combobox", { name: "Status", exact: true }).selectOption("active");
  await page.getByRole("button", { name: "Apply filters" }).click();
  await expect(page.getByRole("table", { name: "Tenants" }).getByRole("row")).toHaveCount(2);
  await expect(page.getByRole("link", { name: slug })).toBeVisible();

  await page.getByRole("link", { name: "Models and Providers" }).click();
  const row = page.getByRole("row", { name: /^mock-east/ });
  await row.getByRole("combobox").selectOption("disable");
  await row.getByRole("button", { name: "Apply action" }).click();
  await reason(page, "Exercise deployment override");
  await expect(row.getByRole("cell", { name: "Disabled", exact: true })).toBeVisible();
  await row.getByRole("combobox").selectOption("enable");
  await row.getByRole("button", { name: "Apply action" }).click();
  await reason(page, "Restore the deployment");
  await expect(row.getByRole("cell", { name: "Available", exact: true })).toBeVisible();
});

test("account session revocation and password rotation", async ({ browser, page }) => {
  test.setTimeout(100_000);
  await signIn(page);
  const secondaryAgent = "Dashboard E2E secondary session";
  const sibling = await browser.newContext({ baseURL: new URL(page.url()).origin, userAgent: secondaryAgent });
  try {
    const otherPage = await sibling.newPage();
    await signIn(otherPage);
    await page.goto("/account");
    await expect(page.getByRole("heading", { name: "Active sessions" })).toBeVisible();
    const secondarySession = page.getByRole("row", { name: new RegExp(secondaryAgent) });
    await secondarySession.getByRole("button", { name: "Revoke session" }).click();
    await reason(page, "Close the secondary browser session");
    await expect(secondarySession).toHaveCount(0);
    await otherPage.goto("/");
    await expect(otherPage.getByRole("status").filter({ hasText: "Your session expired. Sign in to continue." })).toBeVisible();

    const original = credential("DASHBOARD_E2E_PASSWORD");
    const rotated = `${original}-rotated`;
    for (const [current, next] of [[original, rotated], [rotated, original]]) {
      await page.goto("/account");
      await page.getByLabel("Current password").fill(current);
      await page.getByLabel("New password").fill(next);
      await page.getByRole("button", { name: "Change password" }).click();
      await reason(page, "Exercise password rotation");
      await expect(page).toHaveURL(/\/login$/);
      await signIn(page, next);
    }
  } finally {
    await sibling.close();
  }
});
