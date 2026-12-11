"""DEV comparisons and one-shot held-out TEST, using only collected outputs."""

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from app.core.auth import AuthContext
from app.eval.collect_routing_data import read_jsonl
from app.eval.routing_dataset import Prompt, dataset_hash, load, subset
from app.eval.routing_metrics import metrics, observations
from app.registry.models import ModelRegistry
from app.routing.features import CONFIG
from app.routing.ml import MLArtifact
from app.routing.router import Router
from app.schemas.chat import ChatRequest


def evaluate(
    records: list[Prompt],
    rows: list[dict[str, Any]],
    artifact: MLArtifact,
    registry: ModelRegistry,
    context: AuthContext,
    *,
    sweep: bool = True,
) -> dict[str, Any]:
    tiers = list(artifact.tiers)
    grid = observations(records, rows, list(tiers))
    records = [r for r in records if r.id in grid]
    router = Router(registry)
    choices = {
        "always_small": dict.fromkeys(grid, tiers[0]),
        "always_powerful": dict.fromkeys(grid, tiers[-1]),
        "oracle": {
            identity: next((t for t in tiers if row[t]["pass"]), tiers[-1])
            for identity, row in grid.items()
        },
    }
    for policy in CONFIG.thresholds:
        choices["rules_" + policy] = {
            r.id: router.decide(
                ChatRequest(
                    model="auto", messages=r.messages, max_tokens=r.metadata.get("max_tokens", 256)
                ),
                context,
                policy,
            ).routed_tier
            for r in records
        }
    probabilities = {r.id: artifact.predict(__import_features(r)) for r in records}
    points = {"ml_" + p: threshold for p, threshold in artifact.thresholds.items()}
    if sweep:
        points.update({f"ml_threshold_{t}": t for t in (0.5, 0.8, 0.9, 0.95, 0.98, 0.995, 1.0)})
    for name, threshold in points.items():
        choices[name] = {
            identity: next((t for t in tiers if values[t] >= threshold), tiers[-1])
            for identity, values in probabilities.items()
        }
    results = {name: metrics(grid, selected, list(tiers)) for name, selected in choices.items()}
    frontier = [
        name
        for name, m in results.items()
        if not any(
            other["notional_cost"] <= m["notional_cost"]
            and other["pass_rate"] >= m["pass_rate"]
            and (other["notional_cost"] < m["notional_cost"] or other["pass_rate"] > m["pass_rate"])
            for other in results.values()
        )
    ]
    return {
        "metrics": results,
        "cost_quality_frontier": frontier,
        "n": len(grid),
        "weak_verifier_samples": sum(
            r.verifier["type"] in ("constraints", "regex") for r in records
        ),
        "interval_method": "Wilson pass-rate; paired percentile bootstrap relative "
        "pass-rate (500 resamples, seed 42)",
    }


def __import_features(record: Prompt) -> Any:
    from app.routing.features import extract

    return extract(
        ChatRequest(
            model="auto",
            messages=record.messages,
            max_tokens=record.metadata.get("max_tokens", 256),
        )
    )


def main() -> None:
    from uuid import UUID

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument("--models", type=Path, default=Path("models.yaml"))
    parser.add_argument("--out", type=Path, default=Path("eval/reports/routing/dev.json"))
    parser.add_argument("--split", choices=["dev", "test"], default="dev")
    parser.add_argument(
        "--test-receipt", type=Path, default=Path("eval/reports/routing/held-out-test-receipt.json")
    )
    parser.add_argument("--leave-one-category-out", action="store_true")
    args = parser.parse_args()
    if args.split == "test" and args.leave_one_category_out:
        parser.error("LOCO fits train and selects dev; it cannot use held-out test")
    records, rows = load(args.corpus), read_jsonl(args.results)
    artifact = MLArtifact.model_validate_json(args.artifact.read_text())
    registry = ModelRegistry.load(args.models)
    context = AuthContext(
        UUID(int=0),
        "offline",
        UUID(int=0),
        tuple(m.name for m in registry.models if m.tier in artifact.tiers),
    )
    if args.split == "test":
        args.test_receipt.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation protects the final split across artifact changes.
        with args.test_receipt.open("x", encoding="utf-8") as receipt:
            json.dump(
                {
                    "artifact_sha256": hashlib.sha256(args.artifact.read_bytes()).hexdigest(),
                    "note": "TEST consumed; do not tune after this run",
                },
                receipt,
            )
    report = evaluate(
        subset(records, args.split), rows, artifact, registry, context, sweep=args.split == "dev"
    )
    if args.leave_one_category_out:
        from app.eval.train_router import fit

        report["leave_one_category_out"] = {}
        for category in sorted({r.category for r in records}):
            train = subset(records, "train", training=True, leave_out=category)
            dev = subset(records, "dev", training=True, leave_out=category)
            fitted = fit(train, dev, rows, artifact.tiers)
            held = [r for r in subset(records, "dev") if r.category == category]
            report["leave_one_category_out"][category] = evaluate(
                held, rows, fitted, registry, context, sweep=False
            )
    report.update(
        split=args.split,
        artifact_metadata=artifact.model_dump(exclude={"models"}),
        corpus_hash=dataset_hash(records),
        limitations="Synthetic English verifiable tasks only; no general quality claims; "
        "free-tier costs are notional. Real evaluation pending unless these are real outputs.",
    )
    if args.split == "test":
        # Append results only; frozen weights, calibration and operating points stay fixed.
        for policy in artifact.thresholds:
            measured = report["metrics"]["ml_" + policy]
            for key in ("pass_rate", "relative_pass_rate", "relative_cost", "n"):
                if measured[key] is not None:
                    artifact.test_metrics[policy + "_" + key] = float(measured[key])
        args.artifact.write_text(artifact.model_dump_json(indent=2), encoding="utf-8")
        report["artifact_metadata"] = artifact.model_dump(exclude={"models"})
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    lines = [
        f"# Routing {args.split} report",
        "",
        report["limitations"],
        "",
        "| Strategy | N | Pass rate | Relative pass | Relative cost | Under | Over |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, result in report["metrics"].items():
        lines.append(
            f"| {name} | {result['n']} | {result['pass_rate']:.3f} | "
            f"{result['relative_pass_rate']} | {result['relative_cost']} | "
            f"{result['under_routing_rate']:.3f} | {result['over_routing_rate']:.3f} |"
        )
    args.out.with_suffix(".md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(args.out), "n": report["n"], "split": args.split}))


if __name__ == "__main__":
    main()
