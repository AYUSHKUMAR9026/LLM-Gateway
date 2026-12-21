"""Publish compact reports, raw artifact hashes, and charts from Phase 12B measurements."""

import argparse
import gzip
import hashlib
import html
import json
import statistics
from collections import defaultdict
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from scripts.performance import (
    BASELINE,
    PRIMARY_PAIRS,
    REPORTS,
    SEED,
    paired_change,
    percentiles,
    write_json,
)

HTTP_NAMES = (
    "gateway-overhead",
    "exact-cache",
    "exact-cache-warm",
    "comparative-benchmark",
    "routing",
    "cascade",
    "dashboard-impact",
    "scalability",
    "resilience-under-load",
)
COLORS = ("#135cbe", "#068773", "#b74a11", "#7e46a3", "#655b27", "#b93369")


def load(path: Path) -> dict[str, Any]:
    report = json.loads(path.read_bytes())
    if not isinstance(report, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return report


def strip_samples(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: strip_samples(item)
            for key, item in value.items()
            if key
            not in {
                "cache_hit_samples_ms",
                "cache_miss_samples_ms",
                "samples_ms",
                "k6_summary",
                "read_samples_ms",
            }
            and (key != "samples" or not isinstance(item, list))
        }
    if isinstance(value, list):
        return [strip_samples(row) for row in value]
    return value


def receipt(path: Path, root: Path) -> dict[str, Any]:
    checksum = hashlib.sha256()
    with path.open("rb") as source:
        while data := source.read(1024 * 1024):
            checksum.update(data)
    return {
        "path": path.relative_to(root).as_posix(),
        "bytes": path.stat().st_size,
        "sha256": checksum.hexdigest(),
    }


def average(values: Iterable[float]) -> float | None:
    data = list(values)
    return statistics.fmean(data) if data else None


def soak_minutes(path: Path) -> list[dict[str, Any]]:
    """Aggregate completed k6 requests in elapsed-minute buckets."""
    first = None
    buckets: dict[int, dict[str, Any]] = defaultdict(
        lambda: {"requests": 0, "unexpected_failures": 0, "latencies_ms": []}
    )
    with gzip.open(path, "rt", encoding="utf-8") as events:
        for line in events:
            event = json.loads(line)
            field = event.get("metric")
            if event["type"] != "Point" or field not in {
                "benchmark_requests",
                "benchmark_unexpected_failures",
                "benchmark_success_latency_ms",
            }:
                continue
            data = event["data"]
            at = datetime.fromisoformat(data["time"])
            if first is None:
                first = at
            minute = max(0, int((at - first).total_seconds() // 60))
            bucket = buckets[minute]
            if field == "benchmark_requests":
                bucket["requests"] += int(data["value"])
            elif field == "benchmark_unexpected_failures":
                bucket["unexpected_failures"] += int(data["value"])
            else:
                bucket["latencies_ms"].append(float(data["value"]))
    return [
        {
            "minute": minute,
            "requests": bucket["requests"],
            "unexpected_failures": bucket["unexpected_failures"],
            "successful_latency_ms": percentiles(bucket["latencies_ms"]),
        }
        for minute, bucket in sorted(buckets.items())
    ]


def soak_clock_audit(path: Path) -> dict[str, Any]:
    """Expose wall-clock gaps that can invalidate a nominal continuous soak."""
    first: datetime | None = None
    previous: datetime | None = None
    maximum_gap = 0.0
    requests = 0
    with gzip.open(path, "rt", encoding="utf-8") as events:
        for line in events:
            event = json.loads(line)
            if event.get("type") != "Point" or event.get("metric") != "benchmark_requests":
                continue
            current = datetime.fromisoformat(event["data"]["time"].replace("Z", "+00:00"))
            if first is None:
                first = current
            if previous is not None:
                maximum_gap = max(maximum_gap, (current - previous).total_seconds())
            previous = current
            requests += 1
    return {
        "request_points": requests,
        "first_event_utc": first.isoformat() if first else None,
        "last_event_utc": previous.isoformat() if previous else None,
        "wall_clock_span_seconds": (previous - first).total_seconds()
        if first and previous
        else None,
        "maximum_inter_request_clock_gap_seconds": maximum_gap,
        "continuous_clock_target_seconds": 1800,
        "clock_consistent_with_active_duration": maximum_gap <= 300,
    }


def arm_summary(trials: list[dict[str, Any]]) -> dict[str, Any]:
    valid = [trial for trial in trials if trial["valid"]]
    accounted = [trial["accounting"] for trial in valid if trial.get("accounting") is not None]
    latency = [trial["latency_ms"] for trial in valid if trial["latency_ms"]]
    requests = sum(trial["requests"] for trial in valid)
    errors = sum(trial["unexpected_failures"] for trial in valid)
    return {
        "valid_windows": len(valid),
        "total_windows": len(trials),
        "successful": sum(x["successful"] for x in valid),
        "requests": requests,
        "policy_rejections": sum(x.get("policy_rejections", 0) for x in valid),
        "scripted_rejection_responses": sum(
            x.get("scripted_rejection_responses", 0) for x in valid
        ),
        "unexpected_error_rate": errors / requests if requests else None,
        "mean_ms": average(x["mean"] for x in latency),
        "mean_window_p50_ms": average(x["p50"] for x in latency),
        "mean_window_p95_ms": average(x["p95"] for x in latency),
        "mean_window_p99_ms": average(x["p99"] for x in latency),
        "successful_rps": average(x["successful_rps"] for x in valid),
        "mean_provider_calls": average(x["provider_calls"] for x in valid),
        "observed_cache_hit_rate": average(
            x["observed_cache_hit_rate"]
            for x in accounted
            if x["observed_cache_hit_rate"] is not None
        ),
        "mean_notional_cost_usd": average(float(x["notional_cost"]) for x in accounted),
        "mean_notional_savings_usd": average(float(x["notional_total_savings"]) for x in accounted),
        "mean_shared_process_cpu_core_percent": average(
            x["process_cpu_core_percent"] for x in valid
        ),
        "peak_memory_bytes": None,
        "max_sampled_window_endpoint_rss_kib": max(
            (
                x[key]
                for x in valid
                for key in ("process_rss_before_kib", "process_rss_after_kib")
                if x.get(key) is not None
            ),
            default=None,
        ),
        "mean_provider_call_reduction": average(
            x["provider_call_reduction"]
            for x in valid
            if x.get("provider_call_reduction") is not None
        ),
        "accounting": {
            "nonzero_cost_cache_hits": sum(x["nonzero_cost_cache_hits"] for x in accounted),
            "outstanding_reservations_sum": sum(
                x["active_reservations_after_flush"] for x in accounted
            ),
            "usage_drops": sum(x["usage_drops"] for x in valid),
        },
    }


def summarize_http(report: dict[str, Any]) -> list[dict[str, Any]]:
    result = []
    for case in report.get("cases", []):
        if not {"name", "concurrency", "mock_latency_ms", "requests"} <= case.keys():
            continue
        trials = case.get("trials", [])
        # Replica resilience records contain provider call counts too, but are
        # phase-based observations rather than paired HTTP benchmark trials.
        if not trials or not all(
            {"valid", "requests", "successful", "pair", "arm"} <= trial.keys() for trial in trials
        ):
            continue
        complete: dict[int, dict[str, Any]] = {}
        for trial in trials:
            if trial["valid"] and trial["requests"] == trial["successful"]:
                complete.setdefault(trial["pair"], {})[trial["arm"]] = trial
        matched = [
            (pair["baseline"], pair["candidate"]) for pair in complete.values() if len(pair) == 2
        ]
        mean_pairs = [(a["latency_ms"]["mean"], b["latency_ms"]["mean"]) for a, b in matched]
        result.append(
            {
                "case": case["name"],
                "concurrency": case["concurrency"],
                "mock_latency_ms": case["mock_latency_ms"],
                "requests_per_window": case["requests"],
                "baseline": arm_summary([trial for trial in trials if trial["arm"] == "baseline"]),
                "candidate": arm_summary(
                    [trial for trial in trials if trial["arm"] == "candidate"]
                ),
                "paired": case.get("paired"),
                "all_success_pairs": len(matched),
                "all_success_pair_target_met": len(matched) >= PRIMARY_PAIRS,
                "paired_mean_ms_all_success_windows": paired_change(mean_pairs, SEED),
                "paired_relative_mean_percent_all_success_windows": paired_change(
                    [
                        (0, 100 * (candidate - baseline) / baseline)
                        for baseline, candidate in mean_pairs
                        if baseline > 0
                    ],
                    SEED,
                ),
                "paired_provider_call_reduction_percent_all_success_windows": paired_change(
                    [
                        (
                            0,
                            100
                            * (baseline["provider_calls"] - candidate["provider_calls"])
                            / baseline["provider_calls"],
                        )
                        for baseline, candidate in matched
                        if baseline["provider_calls"]
                    ],
                    SEED,
                ),
            }
        )
    return result


def chart(
    title: str,
    x_label: str,
    y_label: str,
    series: dict[str, list[tuple[float, float]]],
) -> str:
    data = [point for values in series.values() for point in values]
    if not data:
        return ""
    width, height = 820, 300
    x0, y0, right, top = 92, 237, 785, 24
    min_x, max_x = min(x for x, _ in data), max(x for x, _ in data)
    min_y, max_y = min(0, min(y for _, y in data)), max(y for _, y in data)
    max_x = max_x if max_x > min_x else min_x + 1
    max_y = max_y if max_y > min_y else min_y + 1

    def x_at(x: float) -> float:
        return x0 + (x - min_x) * (right - x0) / (max_x - min_x)

    def y_at(y: float) -> float:
        return y0 - (y - min_y) * (y0 - top) / (max_y - min_y)

    parts = [
        f'<section><h2>{html.escape(title)}</h2><svg viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="{html.escape(title)}">'
    ]
    for i in range(6):
        y = min_y + i * (max_y - min_y) / 5
        x = min_x + i * (max_x - min_x) / 5
        py = y_at(y)
        px = x_at(x)
        parts.append(
            f'<path d="M{x0},{py:.2f}H{right}" stroke="#dce3eb"/>'
            f'<text x="{x0 - 8}" y="{py + 4:.2f}" text-anchor="end">{y:.3g}</text>'
            f'<text x="{px:.2f}" y="{y0 + 20}" text-anchor="middle">{x:.3g}</text>'
        )
    parts.append(
        f'<text x="{x0}" y="16">{html.escape(y_label)}</text>'
        f'<text x="{(x0 + right) / 2}" y="{y0 + 44}" '
        f'text-anchor="middle">{html.escape(x_label)}</text>'
    )
    legend = []
    for index, (label, values) in enumerate(series.items()):
        if not values:
            continue
        color = COLORS[index % len(COLORS)]
        points = sorted(values)
        coords = " ".join(f"{x_at(x):.2f},{y_at(y):.2f}" for x, y in points)
        parts.append(f'<polyline points="{coords}" fill="none" stroke="{color}" stroke-width="2"/>')
        for x, y in points:
            parts.append(
                f'<circle cx="{x_at(x):.2f}" cy="{y_at(y):.2f}" r="3.5" fill="{color}">'
                f"<title>{html.escape(label)}, {x:.4g} / {y:.4g}</title></circle>"
            )
        legend.append(f'<li><span style="color:{color}">●</span> {html.escape(label)}</li>')
    parts.append("</svg><ul>" + "".join(legend) + "</ul></section>")
    return "".join(parts)


def charts(
    root: Path,
    reports: dict[str, Any],
    closeout: dict[str, Any],
    loads: list[dict[str, Any]],
    databases: list[dict[str, Any]],
    docker_stats: list[dict[str, Any]],
) -> None:
    panels = []
    overhead = summarize_http(reports.get("gateway-overhead", {}))
    for delay in sorted({row["mock_latency_ms"] for row in overhead}):
        series = {}
        for name in ("baseline", "candidate"):
            for streaming in (0, 1):
                label = ("Direct" if name == "baseline" else "Gateway") + (
                    " SSE" if streaming else " JSON"
                )
                series[label] = [
                    (row["concurrency"], row[name]["successful_rps"])
                    for row in overhead
                    if row["mock_latency_ms"] == delay
                    and row["case"].endswith(str(streaming))
                    and row[name]["successful_rps"] is not None
                ]
        panels.append(
            chart(
                f"Throughput vs concurrency, {delay} ms mock delay",
                "Concurrency",
                "Successful rps",
                series,
            )
        )
    arrivals = [x for x in loads if x["scenario"] == "k6-arrival"]
    rates: dict[str, list[tuple[int, dict[str, Any]]]] = defaultdict(list)
    for run in sorted(arrivals, key=lambda x: x["configuration"]["target_rate"]):
        config = run["configuration"]
        revision = run.get("commit") or "unrecorded"
        label = f"{revision[:7]} {config.get('mode', 'basic')} {config['duration']}"
        rates[label].append((config["target_rate"], run["measurement"]))
    panels.extend(
        [
            chart(
                "Throughput vs offered rate",
                "Offered requests/s",
                "Achieved requests/s",
                {
                    label: [(rate, x["achieved_rps"]) for rate, x in windows]
                    for label, windows in rates.items()
                },
            ),
            chart(
                "Tail latency vs offered rate",
                "Offered requests/s",
                "Milliseconds",
                {
                    f"{label} {percentile}": [
                        (rate, x[field]) for rate, x in windows if x[field] is not None
                    ]
                    for label, windows in rates.items()
                    for percentile, field in (("p95", "p95_ms"), ("p99", "p99_ms"))
                },
            ),
        ]
    )
    cpu, memory = [], []
    for run in arrivals:
        rate = run["configuration"]["target_rate"]
        samples = run["resource_series"]
        points = [
            row["process_rss_kib"] for row in samples if row.get("process_rss_kib") is not None
        ]
        if points:
            memory.append((rate, max(points) / 1024))
        if len(samples) > 1:
            first, last = samples[0], samples[-1]
            elapsed = last["seconds"] - first["seconds"]
            if elapsed > 0:
                cpu.append(
                    (
                        rate,
                        100
                        * (last["process_cpu_seconds"] - first["process_cpu_seconds"])
                        / elapsed,
                    )
                )
    panels.extend(
        [
            chart(
                "Gateway and mock memory vs load",
                "Offered requests/s",
                "Peak sampled RSS (MiB)",
                {"Python process": memory},
            ),
            chart(
                "Gateway and mock CPU vs load",
                "Offered requests/s",
                "CPU utilization (% of one core)",
                {"Python process": cpu},
            ),
        ]
    )
    cache_sources = {
        "Historical cold": reports.get("exact-cache", {}),
        "Closeout cold": closeout.get("exact-cache", {}),
        "Closeout warm": closeout.get("exact-cache-warm", {}),
    }
    panels.append(
        chart(
            "Exact hit rate vs provider-call reduction",
            "Observed hit rate (%)",
            "Provider calls avoided (%)",
            {
                label: [
                    (
                        100 * row["candidate"]["observed_cache_hit_rate"],
                        100 * row["candidate"]["mean_provider_call_reduction"],
                    )
                    for row in summarize_http(report)
                    if row["candidate"]["observed_cache_hit_rate"] is not None
                    and row["candidate"]["mean_provider_call_reduction"] is not None
                ]
                for label, report in cache_sources.items()
            },
        )
    )
    lookup: dict[str, list[tuple[float, float]]] = {}
    for source, report in cache_sources.items():
        for label in ("hit", "miss"):
            samples = [
                value
                for case in report.get("cases", [])
                for trial in case["trials"]
                if trial["valid"] and trial["arm"] == "candidate" and trial.get("accounting")
                for value in trial["accounting"][f"cache_{label}_samples_ms"]
            ]
            stats = percentiles(samples)
            if stats:
                lookup[f"{source} {label}"] = [(q, stats[f"p{q}"]) for q in (50, 90, 95, 99)]
    panels.append(chart("Exact cache latency distributions", "Percentile", "Milliseconds", lookup))
    for label, cost_reports in (("Historical", reports), ("Closeout", closeout)):
        comparative = summarize_http(cost_reports.get("comparative-benchmark", {}))
        if not comparative:
            continue
        costs: dict[str, list[tuple[float, float]]] = {}
        basic_cost = comparative[0]["baseline"]["mean_notional_cost_usd"]
        if basic_cost is not None:
            costs["Basic gateway"] = [(1, basic_cost)]
        for i, row in enumerate(comparative, 2):
            cost = row["candidate"]["mean_notional_cost_usd"]
            if cost is not None and row["case"] != "semantic-experimental":
                costs[row["case"]] = [(i, cost)]
        panels.append(
            chart(
                f"{label} observed notional cost per issued window",
                "Configuration index",
                "Notional USD/window",
                costs,
            )
        )
    soak = {
        f"{run['timestamp'][:16]} {run['configuration'].get('mode', 'basic')}": run
        for run in loads
        if run["scenario"] == "k6-soak"
    }
    for resource in (
        "process_rss_kib",
        "file_descriptors",
        "usage_queue",
        "pending_reconciliations",
    ):
        panels.append(
            chart(
                f"Soak {resource}",
                "Elapsed seconds",
                resource,
                {
                    label: [
                        (row["seconds"], row[resource])
                        for row in run["resource_series"]
                        if row.get(resource) is not None
                    ]
                    for label, run in soak.items()
                },
            )
        )
    panels.append(
        chart(
            "Soak requests per minute",
            "Elapsed minute",
            "Issued requests",
            {
                label: [(row["minute"], row["requests"]) for row in run.get("minute_buckets", [])]
                for label, run in soak.items()
            },
        )
    )
    panels.append(
        chart(
            "Soak tail latency by minute",
            "Elapsed minute",
            "Milliseconds",
            {
                f"{label} {field}": [
                    (row["minute"], row["successful_latency_ms"][field])
                    for row in run.get("minute_buckets", [])
                    if row["successful_latency_ms"] is not None
                ]
                for label, run in soak.items()
                for field in ("p95", "p99")
            },
        )
    )
    if docker_stats:
        started = datetime.fromisoformat(docker_stats[0]["timestamp"])
        container_cpu: dict[str, list[tuple[float, float]]] = defaultdict(list)
        for row in docker_stats:
            at = (datetime.fromisoformat(row["timestamp"]) - started).total_seconds() / 60
            for sample in row["samples"]:
                role = sample["Name"].removeprefix("gateway-phase12b-")
                if role.startswith("perf-run-"):
                    role = "gateway/mock/k6"
                value = sample["CPUPerc"].removesuffix("%")
                if value and value != "--":
                    container_cpu[role].append((at, float(value)))
        panels.append(
            chart(
                "Soak container CPU samples",
                "Minutes from first container sample",
                "CPU utilization (% of one core)",
                dict(container_cpu),
            )
        )
    panels.append(
        chart(
            "Database endpoint p95 by fixture size",
            "Request rows",
            "Milliseconds",
            {
                name: [
                    (db["rows"], db["endpoints"][name]["p95_ms"])
                    for db in databases
                    if name in db["endpoints"]
                ]
                for name in (
                    "overview",
                    "overview_tenant",
                    "timeseries",
                    "savings",
                    "requests_deep",
                )
            },
        )
    )
    panels.append(
        chart(
            "Horizontal scaling efficiency",
            "Gateway instances",
            "Efficiency (%)",
            {
                x["experiment"]: [(1, 100), (2, 100 * x["closed_loop_scaling_efficiency"])]
                for x in reports.get("scalability", {}).get("cases", [])
                if x["closed_loop_scaling_efficiency"] is not None
            },
        )
    )
    panels.append(
        chart(
            "Dashboard polling impact",
            "Window pair",
            "Mean candidate minus idle (ms)",
            {
                f"{label} {x['polling']}": list(
                    enumerate(x["paired"]["mean_latency_ms"]["differences"], 1)
                )
                for label, report in (("Historical", reports), ("Closeout", closeout))
                for x in report.get("dashboard-impact", {}).get("cases", [])
                if x.get("paired")
            },
        )
    )
    panels.append(
        chart(
            "Replica stop and recovery timeline",
            "Window index",
            "HTTP requests",
            {
                "Successes": [
                    (i, t["successful"])
                    for c in reports.get("resilience-under-load", {}).get("cases", [])
                    for i, t in enumerate(c["trials"])
                ],
                "Failures": [
                    (i, t["unexpected_failures"])
                    for c in reports.get("resilience-under-load", {}).get("cases", [])
                    for i, t in enumerate(c["trials"])
                ],
            },
        )
    )
    document = (
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Phase 12B results</title>'
        "<style>body{font:16px system-ui;max-width:900px;margin:30px auto;padding:0 20px}"
        "section{border-top:1px solid #dce3eb;margin:24px 0}svg{width:100%;font-size:13px}"
        "ul{display:flex;gap:20px;flex-wrap:wrap;list-style:none;padding:0}</style>"
        "<h1>Phase 12B provisional measurements</h1>"
        f"<p>Hardening baseline <code>{BASELINE}</code>. Workloads and costs are synthetic.</p>"
        + "".join(panels)
        + "</html>\n"
    )
    (root / "charts.html").write_text(document, encoding="utf-8")


def publish(root: Path) -> None:
    raw = root / "raw"
    if not raw.is_dir():
        raise FileNotFoundError(f"Raw benchmark evidence is required at {raw}")
    reports = {
        name: load(raw / f"{name}.json") for name in HTTP_NAMES if (raw / f"{name}.json").exists()
    }
    closeout = {
        name: load(raw / f"closeout-{name}.json")
        for name in HTTP_NAMES
        if (raw / f"closeout-{name}.json").is_file()
    }
    routing_decision = raw / "routing-isolated-v2.json"
    if not routing_decision.is_file():
        routing_decision = raw / "routing-isolated.json"
    if routing_decision.is_file() and "routing" in reports:
        reports["routing"]["isolated_decisions"] = load(routing_decision)
        reports["routing"]["isolated_decision_source"] = routing_decision.relative_to(
            root
        ).as_posix()
    dependency_path = raw / "resilience-dependencies.json"
    if dependency_path.is_file() and "resilience-under-load" in reports:
        reports["resilience-under-load"]["dependency_experiment"] = load(dependency_path)
    if "gateway-overhead" in reports:
        overhead = reports["gateway-overhead"]
        by_name = {case["name"]: case for case in overhead["cases"]}
        sources = [
            raw / "gateway-overhead.json",
            *sorted(raw.glob("gateway-overhead-retry-*.json")),
        ]
        overhead["measurement_sources"] = []
        for source in sources:
            experiment = load(source)
            overhead["measurement_sources"].append(
                {
                    "path": source.relative_to(root).as_posix(),
                    "commit": experiment["commit"],
                    "timestamp": experiment["timestamp"],
                    "configuration": experiment["configuration"],
                }
            )
            for case in experiment["cases"]:
                old = by_name.get(case["name"])
                if old is None or len(case["trials"]) >= experiment["configuration"][
                    "pairs"
                ] * 2 > len(old["trials"]):
                    by_name[case["name"]] = case
                if by_name[case["name"]] is case or source == sources[0]:
                    by_name[case["name"]]["measurement_source"] = source.relative_to(
                        root
                    ).as_posix()
        overhead["cases"] = sorted(
            by_name.values(),
            key=lambda case: (
                case["mock_latency_ms"],
                case["concurrency"],
                case["name"],
            ),
        )
    loads = [
        report
        for path in sorted((raw / "load").glob("*.json"))
        if ".partial." not in path.name and "measurement" in (report := load(path))
    ]
    for run in loads:
        if run["scenario"] == "k6-soak" and (events := run["measurement"].get("raw_events")):
            event_file = raw / "load" / events
            if event_file.is_file():
                run["minute_buckets"] = soak_minutes(event_file)
                run["event_clock_audit"] = soak_clock_audit(event_file)
    stats_path = raw / "load" / "soak-docker-stats.jsonl"
    docker_stats = (
        [json.loads(line) for line in stats_path.read_text(encoding="utf-8").splitlines() if line]
        if stats_path.exists()
        else []
    )
    databases = [load(path) for path in sorted(raw.glob("db-*.json"))]
    for name, report in reports.items():
        combined = (
            {**report, "closeout_measurement": closeout[name]} if name in closeout else report
        )
        write_json(root / f"{name}.json", strip_samples(combined))
    grouped = {
        "load-testing": [x for x in loads if x["scenario"] != "k6-soak"],
        "soak-test": [x for x in loads if x["scenario"] == "k6-soak"],
        "database-scaling": databases,
    }
    interrupted_soak = raw / "closeout-soak-interruption.json"
    interrupted_holds = raw / "closeout-interrupted-soak-reservations.json"
    for name, data in grouped.items():
        write_json(
            root / f"{name}.json",
            {
                "schema_version": 1,
                "baseline_commit": BASELINE,
                "runs": strip_samples(data),
                "status": "PARTIAL" if data else "NOT RUN",
                **({"external_docker_samples": docker_stats} if name == "soak-test" else {}),
                **(
                    {"interrupted_run": load(interrupted_soak)}
                    if name == "soak-test" and interrupted_soak.is_file()
                    else {}
                ),
                **(
                    {"interrupted_run_reservations": load(interrupted_holds)}
                    if name == "soak-test" and interrupted_holds.is_file()
                    else {}
                ),
            },
        )
    experimental = next(
        (
            case
            for case in reports.get("comparative-benchmark", {}).get("cases", [])
            if case["name"] == "semantic-experimental"
        ),
        None,
    )
    write_json(
        root / "semantic-cache-experimental.json",
        {
            "schema_version": 1,
            "baseline_commit": BASELINE,
            "serving_default": False,
            "prior_held_out_safety": {
                "false_hits": 3,
                "hard_negative_pairs": 144,
                "rate": 3 / 144,
                "target": 0.01,
                "wilson_95": [0.0071, 0.0595],
                "source": "../phase7a.md",
            },
            "performance": strip_samples(experimental),
            "performance_source": "comparative-benchmark.json",
            "development_split_diagnostics": strip_samples(load(raw / "semantic-dev.json"))
            if (raw / "semantic-dev.json").is_file()
            else None,
        },
    )
    write_json(
        root / "summary.json",
        {
            "schema_version": 1,
            "baseline_commit": BASELINE,
            "qualification": "provisional",
            "http": {
                name: summarize_http(report)
                for name, report in reports.items()
                if summarize_http(report)
            },
            "closeout_http": {
                name: summarize_http(report)
                for name, report in closeout.items()
                if summarize_http(report)
            },
            "arrival_windows": [
                {
                    **strip_samples(x["measurement"]),
                    "commit": x["commit"],
                    "baseline_commit": x["baseline_commit"],
                    "topology": x["topology"],
                    "duration": x["configuration"]["duration"],
                    "mode": x["configuration"].get("mode", "basic"),
                }
                for x in loads
                if x["scenario"] == "k6-arrival"
            ],
            "fixture_sizes": [x["rows"] for x in databases],
        },
    )
    files = [
        file
        for file in sorted(raw.rglob("*"))
        if file.is_file() and file.suffix in {".gz", ".json", ".jsonl", ".log", ".prof", ".txt"}
    ]
    write_json(
        root / "artifact-manifest.json",
        {
            "schema_version": 1,
            "baseline_commit": BASELINE,
            "raw_artifacts": [receipt(file, root) for file in files],
        },
    )
    charts(root, reports, closeout, loads, databases, docker_stats)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=Path, default=REPORTS)
    args = parser.parse_args()
    publish(args.reports)


if __name__ == "__main__":
    main()
