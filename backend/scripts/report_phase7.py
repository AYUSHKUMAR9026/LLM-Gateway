"""Render Phase 7A evidence without changing any frozen matching parameters."""

import gzip
import json
import statistics
from pathlib import Path
from typing import Any

from app.services.calibration import CALIBRATION
from app.services.match_guards import GuardPipeline

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "eval/reports"


def read(path: Path) -> dict[str, Any]:
    if path.exists():
        return dict(json.loads(path.read_text(encoding="utf-8")))
    return dict(json.loads(gzip.decompress(Path(str(path) + ".gz").read_bytes())))


def percentage(value: float | None) -> str:
    return "n/a" if value is None else f"{100 * value:.2f}%"


def interval(values: list[float] | None) -> str:
    return "n/a" if values is None else f"[{100 * values[0]:.2f}%, {100 * values[1]:.2f}%]"


def probe(path: Path) -> dict[str, Any]:
    trial = read(path)["probe"]
    before, after = (trial[position]["semantic_performance"] for position in ("before", "after"))
    counts = {
        name: after[name] - before[name]
        for name in ("attempted", "completed", "shed", "timed_out", "errored")
    }
    counts.update(
        {
            "completion_rate": counts["completed"] / max(1, counts["attempted"]),
            "shed_rate": counts["shed"] / max(1, counts["attempted"]),
            "timeout_rate": counts["timed_out"] / max(1, counts["attempted"]),
            "client_errors": trial["client_errors"],
            "mean_ms": trial["mean_ms"],
            "max_lookup_ms": after["stages"]["lookup"]["max_ms"],
            "shed_reasons": after.get("shed_reasons", {}),
            "guard_open_time_fraction": after.get("guard_open_time_fraction"),
            "workers": after.get("embedding_workers"),
            "source": str((path if path.exists() else Path(str(path) + ".gz")).relative_to(ROOT)),
        }
    )
    return counts


def validate_mixed(runs: list[dict[str, Any]]) -> None:
    expected = {
        (delay, concurrency, mode)
        for delay in (500, 1500)
        for concurrency in (5, 20)
        for mode in ("off", "exact", "semantic", "semantic_shadow")
    }
    actual = [(r["delay_ms"], r["concurrency"], r["mode"]) for r in runs]
    if len(actual) != len(expected) or set(actual) != expected:
        raise ValueError("Mixed benchmark requires all 16 distinct matrix combinations")
    if any(len(run["samples"]) != 80 for run in runs):
        raise ValueError("Each mixed benchmark run requires 80 samples")


def main() -> None:
    dev = read(REPORTS / "calibration-dev.json")
    held = read(REPORTS / "test-final.json")
    paired = read(REPORTS / "step0-final/paired.json")
    mixed = read(REPORTS / "mixed.json")
    verification = read(REPORTS / "verification.json")
    validate_mixed(mixed["mixed"])
    guard = GuardPipeline()
    smoke = [
        {
            **row,
            "guard_reason": guard.evaluate(row["a"], row["b"]),
            "guarded_hit": row["hit"] and guard.evaluate(row["a"], row["b"]) is None,
        }
        for row in read(ROOT / "benchmark-phase6-embedding-smoke-compose.json")["embeddings"][
            "smoke"
        ]
    ]
    smoke_false_hits = sum(row["guarded_hit"] for row in smoke if row["kind"] == "near_miss")
    smoke_paraphrase_hits = sum(row["guarded_hit"] for row in smoke if row["kind"] == "paraphrase")
    probes = {
        f"{build}-c{concurrency}": probe(
            REPORTS / f"step0-final/scheduling-{build}-c{concurrency}.json"
        )
        for concurrency in (1, 5, 20)
        for build in ("before", "after")
    }
    lines = [
        "# Phase 7A qualification",
        "",
        "**Qualification failed. Phase 7A is not fully accepted or qualified for "
        "production semantic caching.**",
        "",
        "The matching selection was frozen on dev before the sole held-out run. "
        "Its hard-negative target was missed; runtime retains the predeclared 0.95 "
        "conservative fallback, without re-evaluating or tuning against test. "
        "Earlier failed scheduling experiments remain archived separately. "
        "Benchmark JSON contains individual HTTP samples and stage diagnostics.",
        "",
        "## Scheduling: Topology A, mock provider, unique prompts",
        "",
        "Each row is one 1,000-request burst with default overall deadlines. "
        "Percentages use semantic attempts; client errors are reported separately.",
        "",
        "| Build | C | Completed / attempts | Shed | Timeouts | Errors | Max lookup ms |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for concurrency in (1, 5, 20):
        for build in ("before", "after"):
            values = probes[f"{build}-c{concurrency}"]
            lines.append(
                f"| {build} | {concurrency} | {values['completed']} / {values['attempted']} "
                f"({percentage(values['completion_rate'])}) | {percentage(values['shed_rate'])} "
                f"| {percentage(values['timeout_rate'])} | {values['client_errors']} "
                f"| {values['max_lookup_ms']:.2f} |"
            )
    lines.extend(
        [
            "",
            "### Five alternating pairs, 200 requests per trial",
            "",
            "Positive differences mean the current build was slower. Intervals are paired "
            "Student t intervals with four degrees of freedom. Misses compare against Phase 5.1; "
            "cache-off and exact controls compare against Phase 6.1.",
            "",
            "| Workload | Reference / current mean ms | Mean difference ms | "
            "95% interval ms | Reference / current client errors |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for case, value in paired["paired"].items():
        low, high = value["interval95_ms"]
        trials = {
            phase: [
                row for row in paired["trials"] if row["case"] == case and row["phase"] == phase
            ]
            for phase in ("baseline", "current")
        }
        means = [statistics.mean(row["mean_ms"] for row in trials[p]) for p in trials]
        errors = [sum(row["client_errors"] for row in trials[p]) for p in trials]
        lines.append(
            f"| {case} | {means[0]:.2f} / {means[1]:.2f} | {value['mean_ms']:+.2f} | "
            f"[{low:+.2f}, {high:+.2f}] | {errors[0]} / {errors[1]} |"
        )
    lines.extend(
        [
            "",
            "## Calibration",
            "",
            f"Model `{dev['embedding_model']}`, sentence-transformers "
            f"`{dev['embedding_library_version']}`; candidate {dev['candidate_threshold']}, "
            f"accept {dev['accept_threshold']}; lexicon `{dev['guard_version']}`. "
            "Dataset, lexicon and weight hashes are in the JSON artifacts.",
            "",
            "| Split | Configuration | Paraphrase hits / N | Recall (95% Wilson) | "
            "Hard-negative false hits / N | Rate (95% Wilson) |",
            "| --- | --- | ---: | --- | ---: | --- |",
        ]
    )
    for split, configs in (("dev", dev["dev"]), ("test", held["configurations"])):
        for name, value in configs.items():
            metrics = value["overall"]
            lines.append(
                f"| {split} | {name} | {metrics['true_hits']} / {metrics['positives']} "
                f"| {percentage(metrics['recall'])} {interval(metrics['recall_wilson95'])} "
                f"| {metrics['hard_false_hits']} / {metrics['hard_negatives']} "
                f"| {percentage(metrics['hard_false_hit_rate'])} "
                f"{interval(metrics['hard_false_hit_wilson95'])} |"
            )
    lines.extend(
        [
            "",
            "### Train-only guard contributions",
            "",
            "Individual negative recall uses all 280 train negatives; ordered rejections "
            "count only the first rejecting check. Full ablations are in calibration-dev.json.",
            "",
            "| Guard | Negative / positive rejections | Rejection precision | "
            "Negative recall | Ordered rejections |",
            "| --- | ---: | ---: | ---: | ---: |",
        ]
    )
    for name, contribution in dev["train"].items():
        if name == "timing_us":
            continue
        lines.append(
            f"| {name} | {contribution['negative_rejections']} / "
            f"{contribution['positive_rejections']} | "
            f"{percentage(contribution['rejection_precision'])} | "
            f"{percentage(contribution['negative_recall'])} | "
            f"{contribution['pipeline_rejections']} |"
        )
    lines.extend(
        [
            "",
            "### Dev threshold sweep (selected rows)",
            "",
            "The JSON report contains every 0.005 increment. All rows use 48 positives "
            "and 96 hard negatives; this table does not use held-out predictions.",
            "",
            "| Threshold | A recall | A hard-negative false hits | "
            "B recall | B hard-negative false hits |",
            "| ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for a, b in zip(dev["sweep_A"], dev["sweep_B"], strict=True):
        if any(abs(a["threshold"] - value) < 1e-8 for value in (0.8, 0.82, 0.85, 0.9, 0.95, 1)):
            lines.append(
                f"| {a['threshold']:.3f} | {percentage(a['recall'])} | "
                f"{a['hard_false_hits']}/96 | {percentage(b['recall'])} | "
                f"{b['hard_false_hits']}/96 |"
            )
    lines.extend(
        [
            "",
            "### Held-out categories",
            "",
            "Positive categories show recall; negative categories show false-hit rate. "
            "Every cell includes the count and its 95% Wilson interval. Pair independence "
            "is optimistic because slot substitutions share templates.",
            "",
            "| Category | A: hits / N; rate [95%] | B: hits / N; rate [95%] | "
            "C: hits / N; rate [95%] |",
            "| --- | --- | --- | --- |",
        ]
    )
    for category in held["configurations"]["A"]["categories"]:
        cells = []
        for name in ("A", "B", "C"):
            value = held["configurations"][name]["categories"][category]
            positive = bool(value["positives"])
            hits, count = (
                (value["true_hits"], value["positives"])
                if positive
                else (value["false_hits"], value["negatives"])
            )
            rate = value["recall"] if positive else value["false_hit_rate"]
            ci = value["recall_wilson95"] if positive else value["false_hit_wilson95"]
            cells.append(f"{hits}/{count}; {percentage(rate)} {interval(ci)}")
        lines.append(f"| {category} | " + " | ".join(cells) + " |")
    lines.extend(
        [
            "",
            "## Guard and verifier cost",
            "",
            f"Guard train-pair p50/p95: {dev['train']['timing_us']['p50']:.2f} / "
            f"{dev['train']['timing_us']['p95']:.2f} microseconds. "
            "These measure the ordered pipeline including short circuits.",
            "",
            f"The original 40-pair smoke set has {smoke_false_hits}/20 guarded near-miss "
            f"hits and {smoke_paraphrase_hits}/20 paraphrase hits at its original 0.95 threshold, "
            "using the archived real-model similarities. "
            "This is an offline guard replay, not a new HTTP or model measurement.",
            "",
            "| Verifier | Dev p50 / p95 ms | Dev recall after guards |",
            "| --- | ---: | ---: |",
        ]
    )
    for candidate in dev["verifier_candidates"]:
        name = (
            candidate["model_path"]
            .split("/models--")[-1]
            .split("/snapshots/")[0]
            .replace("--", "/")
        )
        lines.append(
            f"| {name} | {candidate['latency_p50_ms']:.2f} / "
            f"{candidate['latency_p95_ms']:.2f} | "
            f"{percentage(candidate['at_accept_threshold']['recall'])} |"
        )
    lines.extend(
        [
            "",
            "Neither verifier reduced dev false hits beyond the guards; both lost recall. "
            "Verification remains disabled, with no verifier weights shipped in the API image.",
            "",
            "## Mixed traffic",
            "",
            "Each run uses 80 requests: 40 exact repeats, 20 held-out paraphrases and 20 unique "
            "prompts. Seeding occurs at zero delay; timed requests use no-store so hits cannot "
            "change the workload. Each seed has its own context, preventing accidental "
            "cross-seed matches. False-hit counts test source-entry attribution with synthetic "
            "labels and a mock echo provider; they do not measure real answer correctness. "
            "Shadow serves no entries, so its served false-hit count is zero by construction; "
            "this does not validate every hypothetical shadow match. "
            "Costs use mock rates and exclude local embedding CPU.",
            "",
            "| Delay ms | C | Mode | Mean / p50 / p95 ms | Exact / semantic hits | "
            "False hits / client errors | USD saved | Shadow outcomes / projected USD |",
            "| ---: | ---: | --- | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    for run in mixed["mixed"]:
        counts = run["cache_counts"]
        lines.append(
            f"| {run['delay_ms']} | {run['concurrency']} | {run['mode']} "
            f"| {run['mean_ms']:.2f} / {run['p50_ms']:.2f} / {run['p95_ms']:.2f} "
            f"| {counts.get('hit-exact', 0)} / {counts.get('hit-semantic', 0)} "
            f"| {run['false_hits']} / {run['client_errors']} | {run['saved_cost']} "
            f"| {run.get('shadow_outcomes', {})} / {run.get('shadow_estimated_saved_cost', '0')} |"
        )
    performance_pass = all(probes[f"after-c{c}"]["completion_rate"] >= 0.8 for c in (1, 5))
    overhead_pass = all(paired["paired"][f"miss-c{c}"]["mean_ms"] <= 10 for c in (5, 20))
    hard_rate = held["configurations"]["B"]["overall"]["hard_false_hit_rate"]
    checklist = {
        "phase7a_accepted": False,
        "completion_target_c1_c5": performance_pass,
        "mean_overhead_target": overhead_pass,
        "hard_negative_observed_rate_target": hard_rate <= dev["target"],
        "probe_client_errors": sum(v["client_errors"] for v in probes.values()),
        "paired_client_errors": sum(row["client_errors"] for row in paired["trials"]),
        "mixed_client_errors": sum(row["client_errors"] for row in mixed["mixed"]),
        "mixed_runs": len(mixed["mixed"]),
        "mixed_served_false_hits": sum(row["false_hits"] for row in mixed["mixed"]),
        "probe_lookup_margin_met": all(
            probes[f"after-c{c}"]["max_lookup_ms"] <= 160 for c in (1, 5, 20)
        ),
        "hosted_ci": "not verified; see verification record",
        "runtime_accept_threshold": CALIBRATION["accept_threshold"],
        "frozen_dev_accept_threshold": dev["accept_threshold"],
        "smoke_near_miss_false_hits": smoke_false_hits,
    }
    summary = {
        "probes": probes,
        "paired": paired["paired"],
        "acceptance": checklist,
        "test": {name: value["overall"] for name, value in held["configurations"].items()},
        "smoke": smoke,
    }
    lines.extend(
        [
            "",
            "## Acceptance signals",
            "",
            "```json",
            json.dumps(checklist, indent=2),
            "```",
            "",
            "| Criterion | Result |",
            "| --- | --- |",
            "| 1. Starvation, completion, overhead and deadline targets | "
            + (
                "Pass"
                if performance_pass and overhead_pass and checklist["probe_lookup_margin_met"]
                else "Missed; see scheduling measurements and scheduling-findings.md"
            )
            + " |",
            "| 2. Smoke safety and held-out hard-negative rate | "
            f"Smoke {smoke_false_hits}/20 false hits; frozen selection's hard-negative "
            f"rate {percentage(hard_rate)} (target {percentage(dev['target'])}) |",
            "| 3. Held-out recall for A/B/C with counts and intervals | Reported above |",
            "| 4. Guard reasons, shadow outcomes and fail-safe verification | "
            "Covered by the local HTTP, guard and verifier tests |",
            "| 5. Calibration metadata, mismatch warnings and forced overrides | "
            "Artifacts committed; conservative runtime fallback retained; admin tests pass |",
            "| 6. Shadow mode never serves | Covered by HTTP tests and mixed raw samples |",
            "| 7. Regression checks and hosted CI | Local checks recorded in verification.json; "
            "hosted check blocked by GitHub connectivity and missing CLI authentication |",
            "| 8. README and scope boundaries | Updated; Phase 7B features remain deferred |",
            "",
            "## Local validation",
            "",
            f"Default Linux suite: {verification['default_suite']['passed']} passed, "
            f"{verification['default_suite']['deselected']} real-model tests deselected. "
            f"Application statement coverage: {verification['coverage']['percent']:.4f}%; "
            "all application files meet the 90% module gate. Ruff, formatting and strict "
            "mypy pass. Separate cached-weight checks: "
            f"{verification['real_model_suite']['passed']} passed and "
            f"{verification['real_model_suite']['skipped']} optional ONNX check skipped. "
            "These reproduce dev calibration and verifier scores, not held-out finalization.",
            "",
            "The first Linux suite failed because an audit assertion counted an unrelated "
            "background maintenance warning. The assertion now checks the single expected "
            "audit event and its tenant/threshold; the complete rerun passed. Both logs "
            "are preserved. Hosted CI remains unverified: the earlier push could not "
            "connect to github.com:443 and gh reported no login.",
            "",
            "Raw measurements: `step0-final/` (probes and paired samples), `mixed.json`, "
            "`calibration-dev.json`, `test-final.json`; large HTTP files use `.json.gz`. "
            "See `scheduling-findings.md` for the six root-cause hypotheses and limits.",
            "",
            "The interrupted 14-run mixed matrix is preserved as `mixed-partial-14.json.gz`; "
            "the mixed table uses the subsequent complete matrix. Earlier failed and "
            "incomplete scheduling directories remain diagnostic evidence only.",
            "",
            "See `verification.json` for final local checks and hosted CI status. "
            "The calibrated policy is English-oriented and heuristic. Synthetic coverage, "
            "small category sample sizes, romanized non-English text, identifier ambiguity "
            "and limited negation scope leave residual false-hit risk. There is no guarantee "
            "of answer correctness; use shadow mode before enabling semantic reuse.",
            "",
        ]
    )
    (REPORTS / "phase7a.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")
    (REPORTS / "qualification-summary.json").write_text(
        json.dumps(summary, indent=2) + "\n", newline="\n"
    )


if __name__ == "__main__":
    main()
