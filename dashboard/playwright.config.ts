import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  retries: 0,
  workers: 1,
  timeout: 75_000,
  use: {
    ...devices["Desktop Chrome"],
    launchOptions: { executablePath: process.env.DASHBOARD_E2E_CHROMIUM },
    baseURL: process.env.DASHBOARD_E2E_URL ?? "http://localhost:3100",
  },
});
