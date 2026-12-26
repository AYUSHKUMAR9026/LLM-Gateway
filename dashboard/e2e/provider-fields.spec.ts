import { expect, test } from "@playwright/test";
import { randomBytes } from "node:crypto";
import { execFileSync } from "node:child_process";

// Run only against the local real-provider stack. Mutations containing test keys
// are intercepted in the browser, and no provider inference is requested.
test("provider fields resist login autofill and clear submitted secrets", async ({ page, request }) => {
  test.skip(process.env.BYOK_REAL_BROWSER !== "1", "Requires the local real-provider stack.");
  const api = process.env.BYOK_TEST_API ?? "http://localhost:8001";
  const origin = process.env.DASHBOARD_E2E_URL ?? "http://localhost:3101";
  const email = `provider-fields-${randomBytes(6).toString("hex")}@example.test`;
  const password = randomBytes(24).toString("base64url");
  const headers = { Origin: origin };
  const registration = await request.post(`${api}/auth/customer/register`, { headers, data: {
    email, password, confirm_password: password, full_name: "Browser test", workspace_name: "Provider form test",
  } });
  expect(registration.status()).toBe(202);
  const token = execFileSync("docker", ["exec", "gateway-byok-demo-api-1", "python", "-c",
    "import pathlib, sys; print(next(p.read_text().split('Your single-use token is ')[1].strip() for p in pathlib.Path('/tmp/byok-email').glob('*.eml') if ('To: '+sys.argv[1]) in p.read_text()))", email], { encoding: "utf8" }).trim();
  expect((await request.post(`${api}/auth/customer/verify-email`, { headers, data: { token } })).status()).toBe(200);
  await page.goto("/customer-login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await page.getByRole("link", { name: "Provider connections" }).click();
  const groups = page.getByRole("group", { name: "New provider connection" });
  await expect(groups).toHaveCount(3);
  let submitted = 0;
  await page.route("**/api/customer/providers", async route => {
    if (route.request().method() !== "POST") return route.continue();
    submitted++;
    await route.fulfill({ status: 201, json: {} });
  });
  const prefixes = ["AQ.", "gsk_", "sk-"];
  for (let index = 0; index < 3; index++) {
    const group = groups.nth(index);
    const name = group.getByLabel("Connection name");
    const secret = group.getByLabel("Provider API key");
    const button = group.getByRole("button", { name: "Save connection" });
    await expect(name).toHaveValue("");
    await expect(secret).toHaveValue("");
    await expect(name).toHaveAttribute("autocomplete", "off");
    await expect(secret).toHaveAttribute("autocomplete", "new-password");
    await expect(secret).toHaveAttribute("type", "password");
    expect(await secret.evaluate(input => input.closest("form"))).toBeNull();
    // Simulate a manager changing DOM values without producing React events.
    await name.evaluate((input, value) => { (input as HTMLInputElement).value = value; }, email);
    await secret.evaluate((input, value) => { (input as HTMLInputElement).value = value; }, password);
    await button.click();
    await expect(page.getByRole("alert").filter({ hasText: /autofill|valid provider API key/ })).toBeVisible();
    expect(submitted).toBe(index);
    // A manager that emits an input event is also caught by the key-format check.
    await name.fill("Test connection");
    await secret.fill("ordinary-login-password");
    await button.click();
    await expect(page.getByRole("alert").filter({ hasText: "valid provider API key" })).toBeVisible();
    expect(submitted).toBe(index);
    await secret.fill(`${prefixes[index]}test-provider-credential`);
    await button.click();
    await expect(secret).toHaveValue("");
    await expect(name).toHaveValue("");
    expect(submitted).toBe(index + 1);
  }
  await page.reload();
  for (const group of await groups.all()) {
    await expect(group.getByLabel("Connection name")).toHaveValue("");
    await expect(group.getByLabel("Provider API key")).toHaveValue("");
  }
});
