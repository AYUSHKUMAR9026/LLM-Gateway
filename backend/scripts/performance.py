"""Phase 12B workloads, evidence metadata, and paired statistics."""

import argparse
import hashlib
import json
import math
import os
import platform
import random
import shutil
import statistics
import subprocess
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypedDict

ROOT = Path(__file__).resolve().parents[2]
BASELINE = "bd9ba23033d9ff5f9f6ea6444c7ba0b3187779de"
SEED = 12002
REPORTS = Path(os.environ.get("PERFORMANCE_REPORTS", ROOT / "backend/eval/reports/performance"))
PROFILES = (0, 25, 50, 75, 90)
PRIMARY_PAIRS = 5
ERROR_LIMIT = 0.01
P95_LIMIT_MS = 250
CLOCK_DRIFT_LIMIT = 2.0


class WorkItem(TypedDict):
    index: int
    tenant: str
    kind: str
    complexity: str
    prompt: str
    temperature: float
    streaming: bool
    structured: bool
    bypass: bool
    generation: int


def trace(seed: int, profile: str, count: int = 1000) -> list[WorkItem]:
    if count < 1 or profile not in {"mixed", *(f"exact-{rate}" for rate in PROFILES)}:
        raise ValueError("Invalid trace profile or request count")
    rng = random.Random(seed)
    result: list[WorkItem] = []
    reusable: list[WorkItem] = []
    repeat_percent = 25 if profile == "mixed" else int(profile.split("-")[1])
    repeat_indexes = set(rng.sample(range(1, count), min(count - 1, count * repeat_percent // 100)))
    controls = ("settings", "other-tenant", "volatile", "bypass", "generation")
    control_every = 25 if repeat_percent == 90 else 10
    generation = 0
    for i in range(count):
        if i in repeat_indexes and reusable:
            result.append({**rng.choice(reusable), "index": i, "kind": "repeat"})
            continue
        complexity = ("simple", "medium", "complex")[i % 3]
        kind = "unique"
        if reusable and i % control_every == 1:
            kind = controls[(i // control_every) % len(controls)]
        if kind == "generation":
            generation += 1
            prior = reusable[-1]
            reusable.clear()
            refreshed: WorkItem = {**prior, "index": i, "kind": kind, "generation": generation}
            result.append(refreshed)
            reusable.append(refreshed)
            continue
        if kind in {"settings", "other-tenant"}:
            prior = reusable[-1]
            result.append(
                {
                    **prior,
                    "index": i,
                    "kind": kind,
                    "temperature": 0.4 if kind == "settings" else prior["temperature"],
                    "tenant": "b" if kind == "other-tenant" else prior["tenant"],
                }
            )
            continue
        subject = f"scenario {seed}-{i}"
        instruction = {
            "simple": f"Describe {subject} in one sentence.",
            "medium": f"Summarize {subject} and list two next steps.",
            "complex": f"Analyze {subject}, compare trade-offs, and justify a recommendation.",
        }[complexity]
        if kind == "volatile":
            instruction = f"What is the latest news today about {subject}?"
        if profile == "mixed" and kind == "unique" and reusable and i % 7 == 0:
            kind = "paraphrase"
            instruction = f"Answer this in different words: {reusable[-1]['prompt']}"
        item: WorkItem = {
            "index": i,
            "tenant": "a",
            "kind": kind,
            "complexity": complexity,
            "prompt": instruction,
            "temperature": 0,
            "streaming": profile == "mixed" and i % 11 == 0,
            "structured": profile == "mixed" and i % 13 == 0,
            "bypass": kind == "bypass",
            "generation": generation,
        }
        result.append(item)
        if kind == "unique" and not item["streaming"]:
            reusable.append(item)
    return result


def json_bytes(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=True, sort_keys=True, indent=2, allow_nan=False) + "\n"
    ).encode()


def workload_manifest(seed: int = SEED) -> dict[str, Any]:
    profiles = {}
    for profile in ("mixed", *(f"exact-{rate}" for rate in PROFILES)):
        items = trace(seed, profile)
        profiles[profile] = {
            "requests": len(items),
            "sha256": hashlib.sha256(json_bytes(items)).hexdigest(),
            "kinds": dict(sorted(Counter(row["kind"] for row in items).items())),
            "streaming": sum(row["streaming"] for row in items),
            "structured": sum(row["structured"] for row in items),
        }
    return {"schema_version": 1, "baseline_commit": BASELINE, "seed": seed, "profiles": profiles}


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_suffix(path.suffix + ".tmp")
    scratch.write_bytes(json_bytes(value))
    for attempt in range(8):
        try:
            scratch.replace(path)
            return
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.05 * 2**attempt)


def command(*args: str) -> str | None:
    try:
        result = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def read_values(path: str) -> dict[str, str]:
    source = Path(path)
    if not source.exists():
        return {}
    return dict(
        line.replace(":", "", 1).split(maxsplit=1)
        for line in source.read_text().splitlines()
        if len(line.split()) >= 2
    )


def host() -> dict[str, Any]:
    resources: dict[str, Any]
    if sys.platform == "win32":
        probe = command(
            "powershell",
            "-NoProfile",
            "-Command",
            "$os=Get-CimInstance Win32_OperatingSystem; "
            "@{cpu=(Get-CimInstance Win32_Processor | Select-Object -First 1).Name; "
            "ram_bytes=1024*$os.FreePhysicalMemory; "
            "cpu_percent=(Get-CimInstance Win32_Processor | "
            "Measure-Object LoadPercentage -Average).Average} | ConvertTo-Json -Compress",
        )
        resources = json.loads(probe) if probe else {}
    else:
        resources = {}
        if Path("/proc/meminfo").is_file():
            memory = Path("/proc/meminfo").read_text().splitlines()
            resources["ram_bytes"] = next(
                int(line.split()[1]) * 1024 for line in memory if line.startswith("MemAvailable:")
            )
        if Path("/proc/cpuinfo").is_file():
            resources["cpu"] = next(
                (
                    line.split(":", 1)[1].strip()
                    for line in Path("/proc/cpuinfo").read_text().splitlines()
                    if line.startswith("model name")
                ),
                None,
            )
    cores = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    docker_info = command(
        "docker", "info", "--format", "{{.ServerVersion}} {{.NCPU}} {{.MemTotal}}"
    )
    warnings = []
    if any(part.lower().startswith(("onedrive", "dropbox", "icloud")) for part in ROOT.parts):
        warnings.append("synchronized_repository_path")
    if not docker_info:
        warnings.append("docker_daemon_unavailable")
    elif int(docker_info.split()[-1]) < 4 * 1024**3:
        warnings.append("docker_memory_below_4_gib")
    if resources.get("ram_bytes", 2 * 1024**3) < 2 * 1024**3:
        warnings.append("available_memory_below_2_gib")
    if (resources.get("cpu_percent") or 0) > 25:
        warnings.append("background_cpu_above_25_percent_at_sampling")
    return {
        "os": platform.platform(),
        "cpu_model": resources.get("cpu") or platform.processor(),
        "available_cores": cores,
        "available_ram_bytes": resources.get("ram_bytes"),
        "background_cpu_percent_sample": resources.get("cpu_percent"),
        "python": platform.python_version(),
        "docker_client": command("docker", "--version"),
        "docker_server_cores_memory_bytes": docker_info,
        "k6": command("k6", "version"),
        "repo_disk_free_bytes": shutil.disk_usage(ROOT).free,
        "warnings": warnings,
    }


def evidence(scenario: str, topology: str, configuration: dict[str, Any]) -> dict[str, Any]:
    commit = command("git", "rev-parse", "HEAD") or os.environ.get("PERFORMANCE_COMMIT")
    tree_clean = command("git", "status", "--porcelain", "--untracked-files=no")
    if tree_clean is None:
        tree_clean = os.environ.get("PERFORMANCE_TREE_CLEAN")
    return {
        "schema_version": 1,
        "baseline_commit": BASELINE,
        "baseline_status": "provisional",
        "commit": commit,
        "tracked_tree_clean": tree_clean == "" or tree_clean == "1",
        "timestamp": datetime.now(UTC).isoformat(),
        "scenario": scenario,
        "topology": topology,
        "configuration": configuration,
        "environment": host(),
    }


def percentiles(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    ordered = sorted(values)
    return {
        "mean": statistics.fmean(ordered),
        **{f"p{p}": ordered[math.ceil(len(ordered) * p / 100) - 1] for p in (50, 90, 95, 99)},
        "max": ordered[-1],
    }


def paired_order(seed: int, count: int) -> list[tuple[str, str]]:
    rng = random.Random(seed)
    return [
        ("baseline", "candidate") if rng.randrange(2) else ("candidate", "baseline")
        for _ in range(count)
    ]


def paired_change(pairs: list[tuple[float, float]], seed: int) -> dict[str, Any]:
    differences = [candidate - baseline for baseline, candidate in pairs]
    result: dict[str, Any] = {
        "pairs": len(pairs),
        "differences": differences,
        "mean_change": statistics.fmean(differences) if differences else None,
        "ci95": None,
        "method": "percentile bootstrap of paired window differences (10000 resamples)",
    }
    if len(pairs) >= PRIMARY_PAIRS:
        rng = random.Random(seed)
        distribution = sorted(
            statistics.fmean(rng.choices(differences, k=len(pairs))) for _ in range(10000)
        )
        result["ci95"] = [distribution[249], distribution[9749]]
    return result


def invalid_reasons(
    *, expected: int, observed: int, dropped: int, healthy: bool, semantics_match: bool
) -> list[str]:
    return [
        reason
        for reason, invalid in (
            ("incomplete_window", expected != observed),
            ("load_generator_dropped_work", dropped > 0),
            ("failed_preflight", not healthy),
            ("workload_or_response_contract_mismatch", not semantics_match),
        )
        if invalid
    ]


def reduction(baseline: float, observed: float) -> float | None:
    return (baseline - observed) / baseline if baseline > 0 else None


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", choices=("environment", "manifest", "trace"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--profile", default="mixed")
    parser.add_argument("--seed", default=SEED, type=int)
    args = parser.parse_args()
    if args.artifact == "environment":
        artifact: object = evidence("host-preflight", "none", {})
    elif args.artifact == "manifest":
        artifact = workload_manifest(args.seed)
    else:
        artifact = {
            "baseline_commit": BASELINE,
            "profile": args.profile,
            "seed": args.seed,
            "requests": trace(args.seed, args.profile),
        }
    write_json(args.output, artifact)


if __name__ == "__main__":
    main()
