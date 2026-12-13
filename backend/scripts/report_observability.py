"""Render qualification tables from retained raw Topology A observations."""

import json
import statistics
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1] / "eval/reports/observability"
CASES = ("explicit", "auto", "cache_hit", "cascade_accept")
STAGES = (
    "auth",
    "route",
    "admission",
    "cache_lookup",
    "execute",
    "evaluate",
    "settle",
    "log_enqueue",
)


def load(name: str) -> dict[str, Any]:
    return json.loads((ROOT / name).read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def table(headers: list[str], rows: list[list[str]]) -> str:
    return "\n".join(
        "| " + " | ".join(row) + " |" for row in [headers, ["---"] * len(headers), *rows]
    )


def distribution(values: list[float]) -> tuple[float, float]:
    return statistics.median(values), sorted(values)[int(len(values) * 0.95)]


def main() -> None:
    data = load("benchmark-final.json")
    micro = load("scrape-micro-final.json")
    escalation = load("step0-escalation-final.json")["escalation"][0]
    verification = load("verification.json")
    invalid = [t for t in data["trials"] if not t["valid"]]
    lines = [
        "# Phase 10 qualification",
        "",
        "Runtime revision: `"
        + data["revision"]
        + "`; Phase 9 baseline: `"
        + data["baseline"]
        + "`.",
        "Topology A: one Linux container holds generator and API subprocess; separate Compose",
        "PostgreSQL and Redis services. Native container source storage, zero-latency mocks,",
        "default timeouts, 200 requests at concurrency 20. Five alternating triples per case",
        "(Phase 9, off, on; reversed on alternate pairs). No test load during measurements.",
        "This is a shared Windows/WSL2 Docker host, without CPU pinning. Intervals describe",
        "this session and are not worst-case bounds. Diagnostic timers and operation counting",
        "are enabled only in separate trials. All benchmarks use route exposition; Compose",
        "and endpoint tests additionally verify the default separate-port mode.",
        "",
        f"Primary valid trials: **{len(data['trials']) - len(invalid)}/{len(data['trials'])}**.",
        "",
        "After measurement, route access without a configured token was made fail-closed,",
        "the separate listener gained restart-safe socket reuse, and stage histograms were",
        "limited to chat requests. Diagnostic stage samples already excluded control requests.",
        "",
        "## Redis carry-over",
        "",
        "Historical Phase 9 failures were unclassified and their individual exception types",
        "cannot be recovered. A 33,411 us EVALSHA stall was observed before Redis recreation;",
        "it exceeded the unchanged 25 ms deadline, but no retained snapshot proves fsync",
        "causality. Native named-volume placement and before/after persistence, SLOWLOG and",
        "latency-history captures are retained. The proven application defects were a top-up",
        "deadline that included event-loop scheduling and infrastructure errors being treated",
        "as limit refusals. Top-ups now use the existing I/O worker deadline and fail mode.",
        "Fail-open permits an unreserved escalation, logs `escalated_unreserved`, counts skipped",
        "accounting and settles actual usage for reconciliation. Fail-closed and genuine limit",
        "refusals block. Default timeouts are unchanged. New exceptions have bounded timeout,",
        "connection, script and other classifications. See the observability runbook for AOF",
        "durability trade-offs and evidence limitations.",
        "",
        table(
            ["Rerun", "Escalations", "Top-ups", "Redis errors", "Valid"],
            [
                [
                    "10% on / same-session off control",
                    str(escalation["escalated"]) + "/200",
                    str(escalation["top_up_calls"]),
                    str(escalation["measured_redis_errors"]),
                    str(escalation["valid"]),
                ]
            ],
        ),
        "",
        "## Request measurements",
        "",
        "Latency percentiles pool the 1,000 requests per variant. Throughput is the mean of",
        "five trial throughputs. Paired differences use five trial means, Student t, df=4.",
        "",
    ]
    rows = []
    pairs = []
    for case in CASES:
        for variant in ("phase9", "off", "on"):
            trials = [t for t in data["trials"] if t["case"] == case and t["variant"] == variant]
            samples = [s["latency_ms"] for t in trials for s in t["samples"]]
            p50, p95 = distribution(samples)
            rows.append(
                [
                    case,
                    variant,
                    f"{statistics.mean(samples):.2f}",
                    f"{p50:.2f}",
                    f"{p95:.2f}",
                    f"{statistics.mean(t['throughput'] for t in trials):.1f}",
                ]
            )
        for comparison, result in data["paired"][case].items():
            lo, hi = result["ci95_ms"]
            pairs.append([case, comparison, f"{result['mean_ms']:+.2f}", f"[{lo:+.2f}, {hi:+.2f}]"])
    lines.extend(
        [
            table(["Case", "Variant", "Mean ms", "p50 ms", "p95 ms", "req/s"], rows),
            "",
            table(["Case", "Comparison", "Delta ms", "95% interval ms"], pairs),
            "",
            "The target of a few milliseconds must be judged against these intervals;",
            "a small point estimate with a wide interval does not establish an upper bound.",
            "The initial 25 ms absolute overhead SLO is an operating target, not a claim",
            "that these high-concurrency mock measurements meet it.",
            "",
            "## Where time goes",
            "",
            "Each cell is **p50 / p95 ms**, from 200 diagnostic requests.",
            "Stage percentiles do not add to request percentiles; settlement can finish after",
            "client delivery. Marks attribute intervening work until the next stage.",
            "",
        ]
    )
    rows = []
    for index, name in enumerate(STAGES):
        row = [name]
        for case in CASES:
            samples = data["stage_trials"][case]["diagnostics"]["stages"]
            assert len(samples) == 200
            p50, p95 = distribution([sample[index] * 1000 for sample in samples])
            row.append(f"{p50:.3f} / {p95:.3f}")
        rows.append(row)
    overhead = ["gateway overhead"]
    for case in CASES:
        values = data["stage_trials"][case]["diagnostics"]["gateway_overhead_seconds"]
        assert len(values) == 200
        p50, p95 = distribution([v * 1000 for v in values])
        overhead.append(f"{p50:.3f} / {p95:.3f}")
    rows.append(overhead)
    lines.extend(
        [
            table(["Stage", *CASES], rows),
            "",
            "Gateway overhead is ASGI/accounting wall time minus the sum of measured upstream",
            "attempt durations (including retries, fallback and cascade), clamped at zero.",
            "",
            table(
                ["Case", "Metric operations / request"],
                [
                    [
                        case,
                        "{:.2f}".format(
                            sum(data["stage_trials"][case]["diagnostics"]["operations"].values())
                            / 200
                        ),
                    ]
                    for case in CASES
                ],
            ),
            "",
            "Operation counts include background and diagnostic control-request operations",
            "during the measurement window; they are an approximate per-request allocation.",
            "",
            table(
                ["Bound operation", "Mean us"],
                [
                    [name, f"{entry['mean']:.3f}"]
                    for name, entry in micro["microseconds_per_operation"].items()
                ],
            ),
            "",
            "Each microbenchmark uses five samples of 100,000 operations. Histogram and gauge",
            "measurements include the small fixed argument wrapper, but no binding lookup.",
            "",
            "## Scraping",
            "",
            "Synthetic tenant scaling uses 30 ASGI scrapes per case under "
            "continuous counter updates.",
            "It measures threaded exposition and standard process collector work, "
            "without DB tenants.",
            "Disabled means tenant labels off; capped means top 50; uncapped means max 500, still",
            "subject to the global budget. Bound series include untouched "
            "pre-bound children; emitted",
            "series count the actual payload. No high-cardinality identity enters another label.",
            "",
            table(
                ["Tenants", "Mode", "Bound", "Emitted", "Bytes", "p50 ms", "p95 ms"],
                [
                    [
                        str(r["tenants"]),
                        r["mode"],
                        str(r["bound_series"]),
                        str(r["series"]),
                        str(r["payload_bytes"]),
                        f"{r['p50_ms']:.2f}",
                        f"{r['p95_ms']:.2f}",
                    ]
                    for r in micro["scrapes"]
                ],
            ),
            "",
        ]
    )
    rows = []
    for case in CASES:
        result = data["scraping"][case]
        delta = result["paired"]
        lo, hi = delta["ci95_ms"]
        scrapes = [v for t in result["trials"] for v in t["scrape_ms"]]
        assert all(t["valid"] for t in result["trials"])
        p50, p95 = distribution(scrapes)
        rows.append(
            [
                case,
                str(len(scrapes)),
                f"{p50:.2f} / {p95:.2f}",
                f"{delta['mean_ms']:+.2f}",
                f"[{lo:+.2f}, {hi:+.2f}]",
            ]
        )
    lines.extend(
        [
            "Five alternating scrape/control pairs at the configured 15-second interval.",
            "These short traffic trials usually contain one scrape each; intervals, not point",
            "estimates alone, determine what request-latency effects this session can resolve.",
            "",
            table(
                ["Case", "Scrapes", "Scrape p50/p95 ms", "Request delta ms", "95% interval ms"],
                rows,
            ),
            "",
            "Earlier 20 Hz stress results are retained separately. Optional Redis/PostgreSQL",
            "exporter service overhead is not qualified; those services are "
            "disabled in these trials.",
            "Their optional profile is provided, and standard process collector cost is included.",
            "",
            "## Acceptance and limitations",
            "",
            "See [verification.json](verification.json) for local and hosted receipts.",
            "All new observability modules achieved 100% coverage in the local full run and latest",
            "focused run, including the exposure fixes. Hosted CI gates",
            "every new module at 90% plus the unchanged combined baseline of 99.9808%.",
            "The metrics catalog, cardinality cap, no-op/safety, stage/GC/loop probes, tokens,",
            "separate listener, multiprocess exposition, real mock errors/cascade/judge and top-up",
            "fail modes are tested. All 21 alerts have positive and idle promtool fixtures; all",
            "six dashboards load and their panel queries parse in the Compose smoke check.",
            "",
            "Review: historical infrastructure cause remains unproven; tenant selection is fixed",
            "at startup; tenant-controlled timing headers are deferred; multiprocess gauges sum",
            "worker-local state and separate-port mode requires one worker. No streaming-provider",
            "TTFT performance guarantee is inferred from non-streaming mock "
            "trials. Optional exporter",
            "overhead is unmeasured. Metrics overhead acceptance depends on the intervals above.",
            "",
            "Dashboard application (11), k6/hardening (12), tracing, aggregation "
            "and alert delivery",
            "are deferred. No prompt, answer or credential content is recorded in these artifacts.",
            "",
            "## Raw artifacts",
            "",
            "- [Final pairs and stages](benchmark-final.json)",
            "- [Final scrape scaling and microbenchmark](scrape-micro-final.json)",
            "- [Step 0 paired rerun](step0-escalation-final.json)",
            "- [Before evidence](redis-before-qualified.json) and [after "
            "evidence](redis-after-qualified.json)",
            "- Earlier `benchmark*.json`, `stages.json` and `scrape-micro*.json` are retained",
            "  diagnostics, not silently substituted final evidence. The initial harness rendered",
            "  unused series before traffic; an early cache validator checked the "
            "wrong header spelling;",
            "  a later full cache case was repeated after two baseline Redis "
            "errors. All originals remain.",
            "",
            "Hosted status: " + str(verification.get("hosted_ci", {}).get("conclusion", "pending")),
            "",
        ]
    )
    (ROOT / "qualification.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    main()
