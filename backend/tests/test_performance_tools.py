import argparse
import asyncio
import gzip
import json
from collections import Counter
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI

from scripts import performance, performance_load
from scripts.performance import (
    PROFILES,
    SEED,
    invalid_reasons,
    paired_change,
    paired_order,
    percentiles,
    reduction,
    trace,
    workload_manifest,
)
from scripts.performance_http import cases
from scripts.performance_load import continuity, metric
from scripts.performance_report import soak_clock_audit, soak_minutes, summarize_http


def test_load_continuity_requires_clock_agreement_and_complete_samples() -> None:
    samples = [
        {
            "seconds": tick,
            "wall_elapsed_seconds": tick,
            "process_rss_kib": 100,
            "file_descriptors": 10,
            "postgres_connections": 2,
            "active_budget_reservations": 0,
            "admission_redis": {"connected_clients": 2},
            "cache_redis": {"connected_clients": 2},
        }
        for tick in range(0, 30, 5)
    ]
    assert continuity(samples, 30, 30, 30)["valid"]
    assert not continuity(samples, 30, 30, 7130)["valid"]
    assert not continuity(samples[:3], 30, 12, 12)["valid"]
    assert not continuity(samples[:3], 30, 30, 30)["valid"]
    samples[2]["wall_elapsed_seconds"] = 3
    assert not continuity(samples, 30, 30, 30)["valid"]


async def test_cancelled_load_preserves_completed_resource_samples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped = asyncio.Event()
    in_second_sample = asyncio.Event()
    process = Mock(returncode=None)

    async def wait() -> int:
        await stopped.wait()
        return 1

    async def sample(*args: object) -> dict[str, int]:
        if series:
            in_second_sample.set()
            await asyncio.Future[None]()
        return {"file_descriptors": 10}

    process.wait = wait
    process.terminate = stopped.set
    monkeypatch.setattr("scripts.performance_load.shutil.which", lambda _: "k6")
    monkeypatch.setattr(performance_load, "SAMPLE_INTERVAL", 0.01)
    monkeypatch.setattr(performance_load, "resource_sample", sample)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=process))
    output = tmp_path / "run.json"
    series: list[dict[str, object]] = []
    task = asyncio.create_task(
        performance_load.k6(
            argparse.Namespace(
                profile="smoke",
                mode="basic",
                stage_timing=False,
                duration="30s",
                rate=20,
                max_vus=5,
            ),
            FastAPI(),
            "http://127.0.0.1:12345",
            {name: {"Authorization": "Bearer synthetic"} for name in ("a", "b")},
            {},
            output,
            series,
        )
    )
    await asyncio.wait_for(in_second_sample.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    saved = output.with_suffix(".resources.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line) for line in saved] == series
    assert len(saved) == 1
    assert stopped.is_set()


@pytest.mark.parametrize("repeat", PROFILES)
def test_exact_trace_repeats_have_a_preceding_eligible_key(repeat: int) -> None:
    items = trace(SEED, f"exact-{repeat}")
    assert items == trace(SEED, f"exact-{repeat}")
    assert sum(row["kind"] == "repeat" for row in items) == 10 * repeat
    seen: set[tuple[int, str, str, float]] = set()
    for row in items:
        key = (row["generation"], row["tenant"], row["prompt"], row["temperature"])
        if row["kind"] == "repeat":
            assert key in seen
        elif row["kind"] in {"unique", "generation"}:
            assert key not in seen
            seen.add(key)


def test_mixed_manifest_freezes_composition_and_order() -> None:
    items = trace(SEED, "mixed")
    report = workload_manifest()["profiles"]["mixed"]
    assert report["requests"] == 1000
    assert report["kinds"] == Counter(row["kind"] for row in items)
    assert {"unique", "repeat", "paraphrase", "volatile"} <= report["kinds"].keys()
    assert report["streaming"] == sum(row["streaming"] for row in items) > 0
    assert report["structured"] > 0
    assert workload_manifest(SEED + 1)["profiles"]["mixed"]["sha256"] != report["sha256"]


def test_comparative_modes_share_scripted_upstream_behavior() -> None:
    args = argparse.Namespace(
        suite="comparative-benchmark",
        comparative_modes=("direct", "exact", "rules", "cascade", "supported"),
        requests=1000,
        concurrencies=[4],
    )
    trials = list(cases(args))
    assert [case[-1] for case in trials] == list(args.comparative_modes)
    for baseline, candidate, items, delay, concurrency, _ in trials:
        assert baseline.reject_percent == candidate.reject_percent == 30
        assert items == trace(SEED, "mixed")
        assert (delay, concurrency) == (50, 4)


def test_paired_statistics_use_window_differences() -> None:
    assert percentiles([]) is None
    sample = percentiles([float(n) for n in range(1, 101)])
    assert sample == {"mean": 50.5, "p50": 50, "p90": 90, "p95": 95, "p99": 99, "max": 100}
    assert paired_change([(1, 3)] * 4, SEED)["ci95"] is None
    assert paired_change([(i, i + 2) for i in range(5)], SEED)["ci95"] == [2, 2]
    assert paired_order(SEED, 5) == paired_order(SEED, 5)
    assert len(set(paired_order(SEED, 5))) == 2


def test_invalidation_and_reduction() -> None:
    assert (
        invalid_reasons(expected=100, observed=100, dropped=0, healthy=True, semantics_match=True)
        == []
    )
    assert invalid_reasons(
        expected=100, observed=99, dropped=1, healthy=True, semantics_match=False
    ) == [
        "incomplete_window",
        "load_generator_dropped_work",
        "workload_or_response_contract_mismatch",
    ]
    assert reduction(0, 0) is None
    assert reduction(100, 25) == 0.75
    assert reduction(100, 125) == -0.25


def test_k6_metric_export_shapes() -> None:
    compact = {
        "metrics": {
            "benchmark_requests": {"count": 12, "rate": 16.5},
            "benchmark_unexpected_failures": {"value": 0.25},
        }
    }
    nested = {
        "metrics": {
            "benchmark_requests": {"values": {"count": 12, "rate": 16.5}},
            "benchmark_unexpected_failures": {"values": {"rate": 0.25}},
        }
    }
    for report in (compact, nested):
        assert metric(report, "benchmark_requests", "count") == 12
        assert metric(report, "benchmark_requests", "rate") == 16.5
        assert metric(report, "benchmark_unexpected_failures", "rate") == 0.25
        assert metric(report, "dropped_iterations", "count") == 0


def test_soak_minutes_keeps_errors_and_missing_latency(tmp_path: Path) -> None:
    file = tmp_path / "events.json.gz"
    points = [
        ("benchmark_requests", "2026-12-20T12:00:00.120000001Z", 1),
        ("benchmark_success_latency_ms", "2026-12-20T12:00:00.120000001Z", 105),
        ("benchmark_requests", "2026-12-20T12:01:01.123000001Z", 1),
        ("benchmark_unexpected_failures", "2026-12-20T12:01:01.123000001Z", 1),
    ]
    with gzip.open(file, "wt") as stream:
        for key, at, value in points:
            stream.write(
                json.dumps(
                    {
                        "metric": key,
                        "type": "Point",
                        "data": {"time": at, "value": value},
                    }
                )
                + "\n"
            )
    first, second = soak_minutes(file)
    assert first["minute"] == 0 and first["successful_latency_ms"]["p95"] == 105
    assert second == {
        "minute": 1,
        "requests": 1,
        "unexpected_failures": 1,
        "successful_latency_ms": None,
    }
    audit = soak_clock_audit(file)
    assert audit["request_points"] == 2
    assert audit["wall_clock_span_seconds"] > 60


def test_reporter_skips_phase_based_replica_trials() -> None:
    report = {
        "cases": [
            {
                "name": "replica-stop",
                "trials": [
                    {
                        "phase": "during-stop",
                        "requests": 300,
                        "successful": 150,
                        "provider_calls": 150,
                    }
                ],
            }
        ]
    }
    assert summarize_http(report) == []


def test_container_evidence_uses_supplied_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PERFORMANCE_COMMIT", "abc123")
    monkeypatch.setenv("PERFORMANCE_TREE_CLEAN", "0")
    monkeypatch.setattr(performance, "command", lambda *args: None)
    monkeypatch.setattr(performance, "host", lambda: {"os": "test"})
    report = performance.evidence("test", "B", {})
    assert report["commit"] == "abc123"
    assert report["tracked_tree_clean"] is False
