"""Summarize retained paired trials without excluding failed trials or requests."""

import json
import statistics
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
        revisions[str(phase)] = {
            "requests": len(samples),
            "mean_ms": statistics.mean(samples),
            "p50_ms": statistics.median(samples),
            "p95_ms": ordered[int(0.95 * (len(samples) - 1))],
            "throughput_rps": len(samples) / sum(t["elapsed_seconds"] for t in trials),
            "fail_open_events": sum(t["fail_open_events"] for t in trials),
            "redis_errors": sum(t["new_redis_errors"] for t in trials),
            "client_errors": sum(t["errors"] for t in trials),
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
        "server": json.loads((ROOT / "redis-server-final.json").read_text()),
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
    target = ROOT / "phase51-verification.json"
    target.write_text(json.dumps(report, indent=2) + "\n")
    print(target)


if __name__ == "__main__":
    main()
