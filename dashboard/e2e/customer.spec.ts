import { expect, test } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { randomBytes } from "node:crypto";
import { execFileSync } from "node:child_process";
import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

function verificationToken(email: string) {
  const directory = process.env.PHASE13_EMAIL_DIRECTORY;
  if (directory) {
    for (const name of readdirSync(directory)) {
      const message = readFileSync(resolve(directory, name), "utf8");
      if (message.includes(`To: ${email}`)) return message.split("Your single-use token is ")[1].trim();
    }
    throw new Error("Verification email missing");
  }
  return execFileSync("docker", ["compose", "exec", "-T", "api", "python", "-c",
    "import pathlib, sys; print(next(p.read_text().split('Your single-use token is ')[1].strip() for p in pathlib.Path('/tmp/byok-email').glob('*.eml') if ('To: '+sys.argv[1]) in p.read_text()))",
    email], { cwd: resolve(process.cwd(), ".."), encoding: "utf8" }).trim();
}

test("self-service onboarding and administrator suspension", async ({ page, context }) => {
  test.skip(process.env.PHASE13_BROWSER !== "1", "Requires isolated BYOK demo configuration.");
  const unique = randomBytes(5).toString("hex");
  const email = `customer-${unique}@example.com`;
  const password = randomBytes(24).toString("base64url");
  if (process.env.CUSTOMER_SCREENSHOTS === "1") {
    await page.goto("/welcome");
    await page.screenshot({ path: resolve(process.cwd(), "../docs/images/public-landing.png") });
  }
  await page.goto("/signup");
  await page.getByLabel("Full name").fill("Demo Customer");
  await page.getByLabel("Workspace name").fill(`BYOK ${unique}`);
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Confirm password").fill(password);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("status")).toContainText("check your email");
  await page.getByRole("link", { name: "Continue" }).click();
  await page.getByLabel("Email token").fill(verificationToken(email));
  await page.getByRole("button", { name: "Continue" }).first().click();
  await expect(page.getByRole("status")).toContainText("updated");
  await page.getByRole("link", { name: "Continue" }).click();
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Welcome, Demo Customer" })).toBeVisible();
  const session = (await context.cookies()).find(cookie => cookie.name === "gateway_customer_session");
  expect(session).toMatchObject({ httpOnly: true, sameSite: "Strict" });
  expect(await page.evaluate(() => JSON.stringify(localStorage))).toBe("{}");
  const screenshot = async (name: string) => {
    if (process.env.CUSTOMER_SCREENSHOTS === "1") {
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: resolve(process.cwd(), `../docs/images/${name}.png`), fullPage: true });
    }
  };
  await screenshot("customer-overview");
  await page.getByRole("link", { name: "Provider connections", exact: true }).click();
  const gemini = page.locator("section").filter({ has: page.getByRole("heading", { name: "Google Gemini" }) });
  await gemini.getByLabel("Connection name").fill("Gemini demo");
  const secret = "mock-gemini-" + randomBytes(16).toString("hex");
  await gemini.getByLabel("Provider API key").fill(secret);
  await gemini.getByRole("button", { name: "Save connection" }).click();
  await expect(gemini.getByText("Gemini demo")).toBeVisible();
  await gemini.getByRole("button", { name: "Test connection" }).click();
  await expect(gemini.getByText("mock_verified", { exact: false })).toBeVisible();
  expect(await page.content()).not.toContain(secret);
  await gemini.locator("summary").filter({ hasText: "Replace key" }).click();
  await gemini.getByLabel("New provider key").fill("mock-rotated-" + randomBytes(16).toString("hex"));
  await gemini.getByRole("button", { name: "Replace key", exact: true }).click();
  await expect(gemini.getByText("unverified", { exact: false })).toBeVisible();
  await gemini.getByRole("button", { name: "Test connection" }).click();
  await expect(gemini.getByText("mock_verified", { exact: false })).toBeVisible();
  await gemini.getByRole("button", { name: "Disable", exact: true }).click();
  await expect(gemini.getByRole("button", { name: "Enable", exact: true })).toBeVisible();
  await gemini.getByRole("button", { name: "Enable", exact: true }).click();
  await expect(gemini.getByRole("button", { name: "Disable", exact: true })).toBeVisible();
  await screenshot("customer-providers");
  await page.getByRole("link", { name: "Models & optimization" }).click();
  await page.locator('input[name="allowed_models"][value="demo-gemini"]').check();
  await page.getByLabel("Default playground model", { exact: false }).selectOption("demo-gemini");
  await page.getByLabel("Cache mode").selectOption("exact");
  await page.getByRole("button", { name: "Save settings" }).click();
  await expect(page.getByRole("status")).toContainText("saved");
  await page.reload();
  await expect(page.getByLabel("Cache mode")).toHaveValue("exact");
  await screenshot("customer-models");
  await page.getByRole("link", { name: "Gateway API keys", exact: true }).click();
  await page.getByLabel("Name", { exact: true }).fill("Application");
  await page.getByRole("button", { name: "Generate gateway API key" }).click();
  await expect(page.getByText("Copy your key now")).toBeVisible();
  if (process.env.GATEWAY_SCREENSHOT_PYTHON) {
    const key = await page.locator(".key-value").textContent();
    if (!key) throw new Error("Mock gateway key was not created.");
    execFileSync(process.env.GATEWAY_SCREENSHOT_PYTHON, [resolve(process.cwd(), "../examples/openai_client_demo.py")], {
      env: { ...process.env, GATEWAY_TENANT_KEY: key, GATEWAY_MODEL: "demo-gemini",
        GATEWAY_BASE_URL: process.env.GATEWAY_SCREENSHOT_API ?? "http://localhost:8002/v1" },
      stdio: "pipe",
    });
  }
  await page.getByRole("button", { name: "Dismiss" }).click();
  await expect(page.getByRole("row").filter({ hasText: "Application" })).toBeVisible();
  await screenshot("customer-api-keys");
  await page.getByRole("link", { name: "Playground", exact: true }).click();
  await page.getByLabel("Prompt", { exact: true }).fill("Hello");
  await page.getByLabel("I understand this may incur provider charges.").check();
  await page.getByRole("button", { name: "Generate" }).click();
  await expect(page.locator('pre[aria-live="polite"]')).toHaveText("0");
  await expect(page.getByLabel("Execution mode")).toHaveValue("single");
  await expect(page.getByText("exact_stored", { exact: true })).toBeVisible({ timeout: 10000 });
  await expect(page.getByRole("button", { name: "Generate" })).toBeEnabled();
  await page.getByRole("button", { name: "Generate" }).click();
  await expect(page.getByText("hit-exact", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Generate" })).toBeEnabled();
  await screenshot("customer-exact-hit");
  await page.getByLabel("Execution mode").selectOption("conversation");
  await page.getByRole("button", { name: "Generate" }).click();
  await expect(page.getByRole("button", { name: "Generate" })).toBeEnabled();
  await page.getByRole("button", { name: "Generate" }).click();
  await expect(page.getByText("2 conversation turns")).toBeVisible();
  await expect(page.getByRole("button", { name: "Generate" })).toBeEnabled();
  await page.getByRole("button", { name: "Reset history" }).click();
  await expect(page.getByText("2 conversation turns")).toHaveCount(0);
  await screenshot("customer-playground");
  await page.getByRole("link", { name: "Usage", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Usage and savings" })).toBeVisible();
  await expect.poll(async () => {
    await page.reload();
    return Number(await page.locator("section.metric").filter({ has: page.getByRole("heading", { name: "Requests", exact: true }) }).locator("strong").textContent());
  }, { timeout: 30000 }).toBeGreaterThan(0);
  await screenshot("customer-usage");
  if (process.env.CUSTOMER_SCREENSHOTS === "1") {
    await page.goto("/dashboard");
    await screenshot("customer-overview");
    await page.goto("/dashboard/models");
    await page.getByLabel("Automatic routing").selectOption("on");
    await page.getByRole("button", { name: "Save settings" }).click();
    await expect(page.getByRole("status")).toContainText("saved");
    await screenshot("customer-models");
    await page.goto("/dashboard/playground");
    await page.locator('select[name="model"]').selectOption("auto");
    await page.getByLabel("Prompt", { exact: true }).fill("What is 2 + 3?");
    await page.getByLabel("I understand this may incur provider charges.").check();
    await page.getByRole("button", { name: "Generate" }).click();
    await expect(page.getByRole("button", { name: "Generate" })).toBeEnabled();
    await expect(page.getByRole("link", { name: "View accounted usage and request details" })).toBeVisible();
    await page.getByRole("link", { name: "View accounted usage and request details" }).click();
    await screenshot("customer-routing");
    if (process.env.CUSTOMER_SEMANTIC_SCREENSHOTS === "1") {
      await page.goto("/dashboard/models");
      await page.getByLabel("Cache mode").selectOption("semantic");
      await page.getByRole("button", { name: "Save settings" }).click();
      await expect(page.getByRole("status")).toContainText("saved");
      await page.goto("/dashboard/playground");
      await page.locator('select[name="model"]').selectOption("auto");
      await page.getByLabel("Prompt", { exact: true }).fill("0+0");
      await page.getByLabel("I understand this may incur provider charges.").check();
      await page.getByRole("button", { name: "Generate" }).click();
      await expect(page.getByText("exact_stored", { exact: true })).toBeVisible({ timeout: 10000 });
      await expect(page.getByRole("button", { name: "Generate" })).toBeEnabled();
      await page.getByLabel("Prompt", { exact: true }).fill("Calculate 0 + 0");
      await page.getByRole("button", { name: "Generate" }).click();
      await expect(page.getByText("hit-semantic", { exact: true })).toBeVisible({ timeout: 10000 });
      await expect(page.getByRole("button", { name: "Generate" })).toBeEnabled();
      await screenshot("customer-semantic-hit");
    }
    await page.goto("/dashboard/integration");
    await expect(page.getByRole("heading", { name: "Developer integration" })).toBeVisible();
    if (process.env.GATEWAY_SCREENSHOT_INTEGRATION === "1") {
      await expect(page.locator("pre").first()).toContainText('model="auto"');
      await screenshot("customer-integration");
    }
  }
  const accessibility = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa"]).analyze();
  expect(accessibility.violations).toEqual([]);
  await page.goto("/login");
  await page.getByLabel("Username").fill(process.env.DASHBOARD_E2E_USERNAME ?? "");
  await page.getByLabel("Password", { exact: true }).fill(process.env.DASHBOARD_E2E_PASSWORD ?? "");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview", exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Customers", exact: true }).click();
  const row = page.getByRole("row").filter({ hasText: email });
  await expect(row).toBeVisible();
  await screenshot("dashboard-customers");
  await row.getByRole("button", { name: "Suspend" }).click();
  await page.getByRole("dialog").getByLabel("Reason").fill("Mock browser test");
  await page.getByRole("dialog").getByRole("button", { name: "Confirm", exact: true }).click();
  await expect(row).toContainText("suspended");
  await page.goto("/dashboard");
  await expect(page).toHaveURL(/customer-login$/);
});
