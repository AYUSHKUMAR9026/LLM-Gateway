import http from "k6/http";
import { Counter, Rate, Trend } from "k6/metrics";
import { scenario } from "k6/execution";

const base = __ENV.PERF_URL;
const keys = [__ENV.PERF_KEY_A, __ENV.PERF_KEY_B];
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(base || "") || keys.some((key) => !key)) {
  throw new Error("An isolated loopback fixture and two synthetic credentials are required");
}

const rate = Number(__ENV.PERF_RATE || 30);
const duration = __ENV.PERF_DURATION || "30s";
const profile = __ENV.PERF_PROFILE || "smoke";
const supported = __ENV.PERF_MODE === "supported";
const requests = new Counter("benchmark_requests");
const success = new Counter("benchmark_success");
const policy = new Counter("benchmark_policy_rejections");
const failures = new Rate("benchmark_unexpected_failures");
const failureCount = new Counter("benchmark_failure_count");
const failureKinds = new Set(["redis_unavailable", "budget_unavailable", "upstream_timeout"]);
const latency = new Trend("benchmark_success_latency_ms", true);
const stageLatency = __ENV.PERF_STAGE_TIMING === "1" ? new Map(
  ["auth", "route", "admission", "cache_lookup", "execute", "evaluate", "settle", "log_enqueue"]
    .map((stage) => [stage, new Trend(`benchmark_stage_${stage}_ms`, true)]),
) : null;
const maxVUs = Number(__ENV.PERF_MAX_VUS || 120);
const stages = [5, 10, 20, 50, 100, 200].filter((target) => target <= maxVUs);
const openLoop = {
  preAllocatedVUs: maxVUs,
  timeUnit: "1s",
  gracefulStop: "5s",
};
const profiles = {
  smoke: { executor: "shared-iterations", vus: 2, iterations: 12, maxDuration: "20s" },
  baseline: { executor: "constant-vus", vus: 5, duration },
  arrival: { ...openLoop, executor: "constant-arrival-rate", rate, duration },
  ramp: {
    executor: "ramping-vus",
    startVUs: 1,
    stages: stages.flatMap((target) => [{ target, duration: "3s" }, { target, duration }]),
  },
  stress: {
    ...openLoop,
    executor: "ramping-arrival-rate",
    startRate: rate,
    stages: [1, 2, 3, 4].map((factor) => ({ target: rate * factor, duration })),
  },
  spike: {
    ...openLoop,
    executor: "ramping-arrival-rate",
    startRate: rate,
    stages: [
      { target: rate, duration },
      { target: rate * 4, duration: "1s" },
      { target: rate * 4, duration: "10s" },
      { target: rate, duration: "1s" },
      { target: rate, duration },
    ],
  },
  soak: { ...openLoop, executor: "constant-arrival-rate", rate, duration },
};
if (!profiles[profile]) throw new Error("Unknown benchmark profile");
export const options = {
  scenarios: { [profile]: profiles[profile] },
  summaryTrendStats: ["min", "avg", "med", "p(90)", "p(95)", "p(99)", "max", "count"],
  thresholds: profile === "smoke" ? { benchmark_unexpected_failures: ["rate==0"] } : {},
  discardResponseBodies: false,
  maxRedirects: 0,
};

export default function () {
  const index = scenario.iterationInTest;
  const streaming = index % 11 === 0;
  const structured = index % 13 === 0;
  const automatic = supported && !streaming && !structured;
  const subject = supported
    ? (index % 5 === 0 ? `unique-${index}` : index % 128)
    : index % 347;
  const payload = {
    model: automatic ? "auto" : "powerful",
    messages: [{ role: "user", content: `Describe scenario ${subject} in one sentence.` }],
    // The evaluator skips the truncation check for intentionally small caps.
    max_tokens: automatic ? 256 : 32,
    temperature: 0,
    stream: streaming,
    ...(structured ? { response_format: { type: "json_object" } } : {}),
  };
  const started = Date.now();
  const res = http.post(`${base}/v1/chat/completions`, JSON.stringify(payload), {
    headers: { Authorization: `Bearer ${keys[index % keys.length]}`, "Content-Type": "application/json" },
    timeout: "10s",
  });
  let valid = false;
  let rejected = false;
  try {
    if (res.status === 200) {
      if (streaming) {
        const frames = res.body.split("\n").filter((line) => line.startsWith("data: "));
        const completed = frames.at(-1) === "data: [DONE]";
        const rendered = frames.slice(0, -1).map((line) => {
          const chunk = JSON.parse(line.slice(6));
          return chunk.choices[0]?.delta?.content || "";
        }).join("");
        valid = completed && rendered === (structured ? '{"result":"Benchmark response."}' : "Benchmark response.");
      } else {
        const body = res.json();
        valid = body.usage.total_tokens === 20
          && body.choices[0].message.content === (structured ? '{"result":"Benchmark response."}' : "Benchmark response.");
      }
    } else if (res.status === 429 || res.status === 402) {
      rejected = ["rate_limit_exceeded", "insufficient_quota"].includes(res.json().error.code);
    }
  } catch (_) {
    valid = false;
  }
  requests.add(1);
  failures.add(!valid && !rejected);
  if (!valid && !rejected) {
    let kind = res.status ? "http_or_contract" : "transport";
    if (res.status >= 500) {
      try {
        const code = res.json().error.code;
        if (failureKinds.has(code)) kind = code;
      } catch (_) {
        // A non-JSON upstream response remains in the HTTP category.
      }
    }
    failureCount.add(1, { kind, status: String(res.status) });
  }
  if (stageLatency) {
    for (const match of (res.headers["Server-Timing"] || "").matchAll(/(\w+);dur=(\d+(?:\.\d+)?)/g)) {
      stageLatency.get(match[1])?.add(Number(match[2]));
    }
  }
  if (rejected) policy.add(1);
  if (valid) {
    success.add(1);
    latency.add(Date.now() - started);
  }
}
