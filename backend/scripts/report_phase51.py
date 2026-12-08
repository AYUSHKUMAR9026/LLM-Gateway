"""Summarize retained paired trials without excluding failed trials or requests."""

import json
import statistics
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def summarize(path: Path) -> dict[str, Any]:
    raw = json.loads(path.read_text())
    revisions = {}
    for phase in (4, 5):
        trials = [t for t in raw["trials"] if t["phase"] == phase]
        samples = [s["latency_ms"] for t in trials for s in t["samples"]]
        ordered = sorted(samples)
        rows = [
            r
            for t in trials
            for r in t["diagnostics"]["metrics"].get("recent_requests", [])[-len(t["samples"]) :]
        ]
        before = [
            sum(c["wait_ms"] for c in r["commands"] if c["phase"] == "before_provider")
            for r in rows
        ]
        after = [
            sum(c["wait_ms"] for c in r["commands"] if c["phase"] != "before_provider")
            for r in rows
        ]
        batches = [b for t in trials for b in t["diagnostics"].get("transport_batches", [])]
        script_calls = sum(
            t["server_commandstats_after"].get("cmdstat_evalsha", {}).get("calls", 0)
            - t["server_commandstats_before"].get("cmdstat_evalsha", {}).get("calls", 0)
            for t in trials
        )
        script_us = sum(
            t["server_commandstats_after"].get("cmdstat_evalsha", {}).get("usec", 0)
            - t["server_commandstats_before"].get("cmdstat_evalsha", {}).get("usec", 0)
            for t in trials
        )
        revisions[str(phase)] = {
            "requests": len(samples),
            "mean_ms": statistics.mean(samples),
            "p50_ms": statistics.median(samples),
            "p95_ms": ordered[int(0.95 * (len(samples) - 1))],
            "throughput_rps": len(samples) / sum(t["elapsed_seconds"] for t in trials),
            "fail_open_events": sum(t["fail_open_events"] for t in trials),
            "redis_errors": sum(t["new_redis_errors"] for t in trials),
            "client_errors": sum(t["errors"] for t in trials),
            "evalsha_server_mean_us": script_us / script_calls if script_calls else 0,
            "all_trials_healthy": all(t["healthy"] for t in trials),
            "worker_cpu_ms_per_request": statistics.mean(
                t["worker_cpu_ms_per_request"] for t in trials
            ),
            "redis_before_provider_wait_ms": statistics.mean(before) if before else 0,
            "redis_after_response_wait_ms": statistics.mean(after) if after else 0,
            "max_commands_before_provider": max(
                (r["by_phase"].get("before_provider", 0) for r in rows), default=0
            ),
            "max_commands_after_provider": max(
                (r["command_count"] - r["by_phase"].get("before_provider", 0) for r in rows),
                default=0,
            ),
            "transport_batch_wall_ms_including_warmup": statistics.mean(
                b["wall_ms"] for b in batches
            )
            if batches
            else 0,
            "transport_batch_cpu_ms_including_warmup": statistics.mean(b["cpu_ms"] for b in batches)
            if batches
            else 0,
        }
    return {
        "raw": path.name,
        "topology": raw["topology"],
        "requests_per_trial": raw["requests"],
        "concurrency": raw["concurrency"],
        "started_at": raw["started_at"],
        "finished_at": raw.get("finished_at"),
        "paired_difference": raw["paired_difference"],
        "revisions": revisions,
        "accuracy": {
            k: {a: b for a, b in v.items() if a != "samples"}
            for k, v in raw.items()
            if k.startswith("accuracy_")
        },
        "outage": {
            k: v for k, v in raw.get("outage", {}).items() if k not in ("samples", "guard_samples")
        },
        "budget_accuracy": {
            k: v for k, v in raw.get("budget_accuracy", {}).items() if k != "records"
        },
    }


def main() -> None:
    results = [
        summarize(ROOT / f"benchmark-phase51-final-{scenario}{topology}.json")
        for topology in ("compose", "host")
        for scenario in ("", "high-")
    ]
    ping = {
        topology: json.loads((ROOT / f"redis-rtt-final-{topology}.json").read_text())
        for topology in ("compose", "host")
    }
    report = {
        "baseline_commit": "1d6a473",
        "redis_command_timeout_seconds": 0.025,
        "redis_connect_timeout_seconds": 0.025,
        "ping": ping,
        "benchmarks": results,
        "server": {
            "disk_stall_evidence": json.loads((ROOT / "redis-server-disk-stall.json").read_text()),
            "latency_cli_log": "redis-cli-latency-final.txt",
        },
        "application_source_commit": "8fe5e3e100cc65c8696e1afafbf1cfd915dfb0c3",
        "environment": {
            "docker_desktop": "4.77.0.228796",
            "backend": "WSL2, Linux 6.6.87.2-microsoft-standard-WSL2",
            "redis": "7.4.10 Alpine, AOF enabled, appendfsync everysec unchanged",
            "topology_a": (
                "API and load generator inside Compose network; code and result staging on "
                "container Linux filesystem; redis:6379; Python 3.12.16; uvloop; benchmark UID 0"
            ),
            "topology_b": (
                "API and load generator on Windows 11 build 26300; published Redis "
                "127.0.0.1:56379; result staging in Windows TEMP; Python 3.12.10; "
                "selector/perf_counter loop"
            ),
            "baseline": (
                "Clean Phase 4 checkout 1d6a473; identical interpreter and loop for both "
                "builds within each topology"
            ),
        },
    }
    for result in results:
        old, new = result["revisions"]["4"], result["revisions"]["5"]
        rtt = ping["compose" if result["topology"] == "A" else "host"]["mean_ms"]
        result["decomposition"] = {
            "critical_path_unloaded_rtt_ms": rtt,
            "incremental_cpu_ms_per_request": new["worker_cpu_ms_per_request"]
            - old["worker_cpu_ms_per_request"],
            "observed_admission_wait_ms": new["redis_before_provider_wait_ms"],
            "little_law_paired_response_difference_ms": result["concurrency"]
            * 1000
            * (1 / new["throughput_rps"] - 1 / old["throughput_rps"]),
            "note": (
                "RTT + incremental CPU describes an uncontended request; loaded waits include "
                "executor/loop queueing. Little's law estimates the closed-load response "
                "difference from throughput, with finite-trial boundary effects. Historical "
                "uninstrumented 250 ms results cannot be uniquely decomposed."
            ),
        }
    report["acceptance"] = {
        "phase_complete": False,
        "root_cause_evidence": True,
        "request_call_budget_and_noop_tests": True,
        "headline_default25_zero_fail_open": all(
            r["revisions"]["5"]["all_trials_healthy"]
            for r in results
            if r["requests_per_trial"] == 200
        ),
        "high_load_default25_zero_fail_open": all(
            r["revisions"]["5"]["all_trials_healthy"]
            for r in results
            if r["requests_per_trial"] == 1000
        ),
        "all_accuracy_scenarios_pass": all(
            a["within_bound"] and a["fail_open_events"] == 0
            for r in results
            for a in r["accuracy"].values()
        ),
        "budget_totals_match": all(
            len({Decimal(v) for v in r["budget_accuracy"].values()}) == 1
            for r in results
            if r["budget_accuracy"]
        ),
        "outage_zero_client_errors": all(
            r["outage"]["outage"]["client_errors"] == 0 for r in results if r["outage"]
        ),
        "local_tests": {
            "passed": 449,
            "coverage_percent": 100 * 3350 / 3351,
            "changed_application_modules_percent": 100,
            "ruff": "passed",
            "strict_mypy": "passed",
        },
        "hosted_application_ci": "https://github.com/AYUSHKUMAR9026/LLM-Gateway/actions/runs/48101379281",
        "remaining_gate": (
            "High-load Redis persistence stalls and host transport timeouts cause real "
            "fail-open; host rate-accuracy trials fail. Defaults and persistence guarantees "
            "were retained. Historical 229 ms cannot be uniquely decomposed after the fact."
        ),
    }
    target = ROOT / "phase51-verification.json"
    target.write_text(json.dumps(report, indent=2) + "\n")
    print(target)


if __name__ == "__main__":
    main()
