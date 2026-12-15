import { randomInt } from "node:crypto";
import { test, expect } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

const pairCount = 5;
const requestsPerWindow = 200;
const concurrency = 20;
const pollerCount = 2;

function percentile(samples: number[], fraction: number) {
  return [...samples].sort((a, b) => a - b)[Math.ceil(samples.length * fraction) - 1];
}

function mean(samples: number[]) {
  return samples.reduce((sum, sample) => sum + sample, 0) / samples.length;
}

function interval(samples: number[]) {
  const average = mean(samples);
  const sumOfSquares = samples.reduce((sum, sample) => sum + (sample - average) ** 2, 0);
  const standardError = Math.sqrt(sumOfSquares / (samples.length - 1) / samples.length);
  const margin = 2.776445 * standardError; // Two-sided 95% Student t critical value, four degrees of freedom.
  return {
    paired_mean_change_ms: average,
    interval_95_ms: [average - margin, average + margin],
  };
}

test("measure Overview and paired proxy latency", async ({ page }, testInfo) => {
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
    const polling = Promise.allSettled(loaded ? Array.from({ length: pollerCount }, async () => {
      let completed = 0;
      while (active) {
        const response = await page.request.get("/", { maxRedirects: 0, timeout: 10_000 });
        try {
          if (!response.ok()) throw new Error(`Overview polling returned HTTP ${response.status()}.`);
          await response.body();
          completed++;
        } finally {
          await response.dispose();
        }
      }
      return completed;
    }) : []);
    const values = new Array<number>(requestsPerWindow);
    try {
      const workers = await Promise.allSettled(Array.from({ length: concurrency }, async (_, worker) => {
        for (let index = worker; index < requestsPerWindow; index += concurrency) {
          const start = performance.now();
          const response = await fetch(`${api}/v1/chat/completions`, {
            method: "POST",
            headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
            body: JSON.stringify({ model: "mock-echo", messages: [{ role: "user", content: "paired mock latency probe" }] }),
            signal: AbortSignal.timeout(10_000),
          });
          await response.arrayBuffer();
          if (!response.ok) throw new Error(`Proxy probe returned HTTP ${response.status}.`);
          values[index] = performance.now() - start;
        }
      }));
      for (const worker of workers) {
        if (worker.status === "rejected") throw worker.reason;
      }
    } finally {
      active = false;
      await polling;
    }
    const pollCounts = (await polling).map((poller) => {
      if (poller.status === "rejected") throw poller.reason;
      return poller.value;
    });
    expect(pollCounts.every((count) => count > 0)).toBe(true);
    return { values, pollCounts };
  }

  await probes(false);
  const pairs = [];
  for (let pair = 0; pair < pairCount; pair++) {
    const loadedFirst = randomInt(2) === 1;
    const first = await probes(loadedFirst);
    const second = await probes(!loadedFirst);
    pairs.push({
      order: loadedFirst ? ["loaded", "idle"] : ["idle", "loaded"],
      idle: loadedFirst ? second : first,
      loaded: loadedFirst ? first : second,
    });
  }
  const summary = {
    pairs: pairs.length, requests_per_window: requestsPerWindow, concurrency, overview_workers: pollerCount,
    pair_order: pairs.map(({ order }) => order),
    dashboard_reads_per_poller: pairs.map(({ loaded }) => loaded.pollCounts),
    idle_mean_ms: mean(pairs.flatMap(({ idle }) => idle.values)),
    loaded_mean_ms: mean(pairs.flatMap(({ loaded }) => loaded.values)),
    idle_mean_p95_ms: mean(pairs.map(({ idle }) => percentile(idle.values, .95))),
    loaded_mean_p95_ms: mean(pairs.map(({ loaded }) => percentile(loaded.values, .95))),
    mean: interval(pairs.map(({ idle, loaded }) => mean(loaded.values) - mean(idle.values))),
    p95: interval(pairs.map(({ idle, loaded }) => percentile(loaded.values, .95) - percentile(idle.values, .95))),
  };
  console.log("Paired proxy evidence", JSON.stringify(summary));
  await testInfo.attach("paired-proxy-latency", { body: JSON.stringify({ summary, pairs }, null, 2), contentType: "application/json" });
});
