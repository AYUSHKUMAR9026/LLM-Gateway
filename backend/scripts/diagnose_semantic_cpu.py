"""Measure unloaded MiniLM service time in the same image as the gateway."""

import argparse
import importlib
import json
import os
import platform
import statistics
import time
from pathlib import Path
from typing import Any

from app.core.config import Settings


def read_system_file(name: str) -> str | None:
    try:
        return Path(name).read_text().strip()
    except OSError:
        return None


def environment(torch: Any) -> dict[str, Any]:
    affinity = getattr(os, "sched_getaffinity", None)
    return {
        "platform": platform.platform(),
        "logical_cpus": os.cpu_count(),
        "affinity": sorted(affinity(0)) if affinity else None,
        "cpu_max": read_system_file("/sys/fs/cgroup/cpu.max"),
        "cpuset": read_system_file("/sys/fs/cgroup/cpuset.cpus.effective"),
        "cpu_stat_before": read_system_file("/sys/fs/cgroup/cpu.stat"),
        "memory_max": read_system_file("/sys/fs/cgroup/memory.max"),
        "torch_version": torch.__version__,
        "torch_interop_threads": torch.get_num_interop_threads(),
        "phase6_embedder_workers": 1,
        "phase6_torch_intraop_threads": 1,
    }


def varied_text(index: int) -> str:
    topics = ("account history", "transit timetable", "music library", "garden irrigation")
    lead = f"Please explain the procedure for {topics[index % len(topics)]}, item {index}."
    return lead + " Compare the current record to the original." * ((index * 17) % 32)


def measure(output: Path, repeats: int, short: bool) -> None:
    torch = importlib.import_module("torch")
    transformers = importlib.import_module("sentence_transformers")
    torch.set_num_threads(1)
    result: dict[str, Any] = {
        "environment": environment(torch),
        "profile": "short" if short else "varied",
        "trials": [],
    }
    config = Settings()
    model = transformers.SentenceTransformer(
        str(config.cache_model_path), device="cpu", local_files_only=True
    )
    max_length = model.max_seq_length
    result["model_default_max_seq_length"] = max_length
    for threads in (1, 2, 4):
        torch.set_num_threads(threads)
        for length in (max_length, 128):
            model.max_seq_length = length
            for batch in (1, 4, 8, 16):
                sample = [
                    f"How can I reset password for account number {i}?" if short else varied_text(i)
                    for i in range(batch)
                ]
                model.encode(sample, batch_size=batch, normalize_embeddings=True)
                times = []
                for _ in range(repeats):
                    before = time.perf_counter()
                    model.encode(sample, batch_size=batch, normalize_embeddings=True)
                    times.append((time.perf_counter() - before) * 1000)
                trial = {
                    "threads": torch.get_num_threads(),
                    "max_length": length,
                    "batch_size": batch,
                    "batch_ms": times,
                    "per_text_ms": statistics.mean(times) / batch,
                    "texts_per_second": 1000 * batch / statistics.mean(times),
                }
                result["trials"].append(trial)
                output.write_text(json.dumps(result, indent=2))
                print(threads, length, batch, round(trial["texts_per_second"], 2), flush=True)
    result["environment"]["cpu_stat_after"] = read_system_file("/sys/fs/cgroup/cpu.stat")
    output.write_text(json.dumps(result, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=15)
    parser.add_argument("--short", action="store_true")
    args = parser.parse_args()
    measure(args.output, args.repeats, args.short)
