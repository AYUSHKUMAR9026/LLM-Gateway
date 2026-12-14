import { test, expect } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

function percentile(samples: number[], fraction: number) {
  return [...samples].sort((a, b) => a - b)[Math.ceil(samples.length * fraction) - 1];
}

function interval(samples: number[]) {
  let state = 314159;
  const bootstrap = Array.from({ length: 3000 }, () => {
    const selection = samples.map(() => {
      state = (Math.imul(1664525, state) + 1013904223) >>> 0;
      return samples[Math.floor(state / 2 ** 32 * samples.length)];
    });
    return selection.reduce((sum, sample) => sum + sample, 0) / selection.length;
  });
  return {
    paired_mean_change_ms: samples.reduce((sum, sample) => sum + sample, 0) / samples.length,
    interval_95_ms: [percentile(bootstrap, .025), percentile(bootstrap, .975)],
  };
}

test("measure Overview and paired proxy latency", async ({ page }) => {
  test.skip(process.env.DASHBOARD_MEASURE !== "1", "Run this separately on an idle Compose stack.");
  test.setTimeout(240_000);
  const { DASHBOARD_E2E_USERNAME: username, DASHBOARD_E2E_PASSWORD: password, DASHBOARD_FIXTURE_KEY: key } = process.env;
  if (!username || !password || !key) throw new Error("Run the Compose fixture script.");
  const api = process.env.DASHBOARD_E2E_API ?? "http://localhost:8000";
  await page.addInitScript(() => {
    const timings: number[] = [];
    Object.defineProperty(window, "overviewLcp", { value: timings });
    new PerformanceObserver((list) => {
      for (const entry of list.getEntries()) timings.push(entry.startTime);
    }).observe({ type: "largest-contentful-paint", buffered: true });
  });
  await page.goto("/login");
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview", exact: true })).toBeVisible();

  const timings = [];
  for (let iteration = 0; iteration < 5; iteration++) {
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Requests over time" })).toBeVisible();
    timings.push(await page.evaluate(async () => {
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const navigation = performance.getEntriesByType("navigation")[0] as PerformanceNavigationTiming;
      const lcp = (window as Window & { overviewLcp?: number[] }).overviewLcp?.at(-1);
      return { ttfb_ms: navigation.responseStart, load_ms: navigation.loadEventEnd, lcp_ms: lcp };
    }));
  }
  const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  console.log("Overview browser evidence", JSON.stringify({ navigation: timings, axe_passes: axe.passes.length, axe_violations: axe.violations.length }));

  async function probes(loaded: boolean) {
    let active = loaded;
    const workers = loaded ? Array.from({ length: 2 }, async () => {
      while (active) {
        const response = await page.request.get("/");
        if (!response.ok()) throw new Error(`Overview polling returned HTTP ${response.status()}.`);
        await response.body();
        await response.dispose();
      }
    }) : [];
    const values: number[] = [];
    try {
      for (let index = 0; index < 25; index++) {
        const start = performance.now();
        const response = await fetch(`${api}/v1/chat/completions`, {
          method: "POST",
          headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
          body: JSON.stringify({ model: "mock-echo", messages: [{ role: "user", content: "paired mock latency probe" }] }),
        });
        await response.arrayBuffer();
        if (!response.ok) throw new Error(`Proxy probe returned HTTP ${response.status}.`);
        values.push(performance.now() - start);
      }
    } finally {
      active = false;
      await Promise.all(workers);
    }
    return values;
  }

  await probes(false);
  const pairs = [];
  for (let pair = 0; pair < 10; pair++) {
    const first = await probes(pair % 2 === 1);
    const second = await probes(pair % 2 === 0);
    pairs.push(pair % 2 === 0 ? { idle: first, loaded: second } : { idle: second, loaded: first });
  }
  console.log("Paired proxy evidence", JSON.stringify({
    pairs: pairs.length, requests_per_window: 25, overview_workers: 2,
    idle_p50_ms: percentile(pairs.flatMap(({ idle }) => idle), .50),
    loaded_p50_ms: percentile(pairs.flatMap(({ loaded }) => loaded), .50),
    idle_p95_ms: percentile(pairs.flatMap(({ idle }) => idle), .95),
    loaded_p95_ms: percentile(pairs.flatMap(({ loaded }) => loaded), .95),
    p50: interval(pairs.map(({ idle, loaded }) => percentile(loaded, .50) - percentile(idle, .50))),
    p95: interval(pairs.map(({ idle, loaded }) => percentile(loaded, .95) - percentile(idle, .95))),
  }));
});
