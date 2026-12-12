"""File-only DEV then protected TEST simulation; runtime evaluator never sees labels."""

import argparse
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from uuid import UUID

from app.core.auth import AuthContext
from app.eval.collect_routing_data import read_jsonl
from app.eval.routing_dataset import Prompt, load, subset
from app.eval.routing_metrics import metrics, observations, wilson
from app.quality.evaluator import EvaluationInput, Evaluator, strip_fence
from app.registry.models import ModelRegistry
from app.routing.router import Router
from app.schemas.chat import ChatRequest


def format_failure(record: Prompt, text: str, finish_reason: str) -> bool:
    """Independent offline taxonomy, never defined by evaluator predictions."""
    if not text.strip() or finish_reason == "length":
        return True
    words = text.split()
    if len(words) >= 20 and max(Counter(words).values()) / len(words) >= 0.8:
        return True
    kind = record.verifier["type"]
    try:
        if kind == "numeric":
            return not math.isfinite(float(text.strip().replace(",", "")))
        if kind == "choice":
            return re.fullmatch(r"\s*(?:answer\s*:\s*)?\(?[A-D]\)?[.\s]*", text, re.I) is None
        if kind in ("json", "schema") or (kind == "constraints" and "count" in record.verifier):
            data = json.loads(strip_fence(text))
            if kind == "json":
                return not isinstance(data, dict) or not set(
                    record.verifier.get("fields", {})
                ) <= set(data)
            if kind == "constraints":
                return not isinstance(data, list)
    except (ValueError, TypeError, RecursionError):
        return True
    return False


def evaluate(
    records: list[Prompt],
    rows: list[dict[str, Any]],
    registry: ModelRegistry,
    *,
    max_escalations: int = 1,
    engine: str = "rules",
    artifact: Path | None = None,
) -> dict[str, Any]:
    tiers = [
        t for t in ("small", "medium", "powerful") if any(row.get("tier") == t for row in rows)
    ]
    if not tiers:
        raise ValueError("No tier outputs")
    texts = {
        (r["prompt_id"], r["tier"]): r
        for r in rows
        if r.get("http_status") == 200 and r.get("resolved_tier", r["tier"]) == r["tier"]
    }
    evaluator = Evaluator()
    verdicts = {}
    for record in records:
        # This adapter is the sole runtime boundary. No record, ID, verifier or
        # expected output enters Evaluator.evaluate, including through metadata.
        request = EvaluationInput(
            tuple(m.text for m in record.messages),
            record.metadata.get("max_tokens", 256),
            record.metadata.get("response_format"),
        )
        for tier in tiers:
            if (record.id, tier) in texts:
                row = texts[record.id, tier]
                verdicts[record.id, tier] = evaluator.evaluate(
                    request, row["text"], finish_reason=row.get("finish_reason", "stop")
                )
    # Join external verifier labels only after deterministic predictions exist.
    grid = observations(records, rows, tiers)
    if not grid:
        raise ValueError("No complete prompt/tier grids")
    records = [r for r in records if r.id in grid]
    router = Router(registry, artifact)
    context = AuthContext(
        UUID(int=0),
        "offline",
        UUID(int=0),
        tuple(m.name for m in registry.models if m.tier in tiers),
        routing_engine=engine,
    )
    routed: dict[str, str] = {
        r.id: router.decide(
            ChatRequest(
                model="auto", messages=r.messages, max_tokens=r.metadata.get("max_tokens", 256)
            ),
            context,
        ).routed_tier
        for r in records
    }
    choices: dict[str, dict[str, str]] = {
        "always_highest": dict.fromkeys(grid, tiers[-1]),
        "always_lowest": dict.fromkeys(grid, tiers[0]),
        "routing_only": routed,
        "oracle": {
            key: min(
                (t for t in tiers if row[t]["pass"]),
                key=lambda t: row[t]["cost"],
                default=tiers[-1],
            )
            for key, row in grid.items()
        },
    }
    attempts: dict[str, dict[str, list[str]]] = {}
    for name, starting in (
        ("cascade_only", dict.fromkeys(grid, tiers[0])),
        ("routing_plus_cascade", routed),
    ):
        selected, paths = {}, {}
        for key, tier in starting.items():
            path = [tier]
            while (
                len(path) <= max_escalations
                and path[-1] != tiers[-1]
                and verdicts[key, path[-1]].verdict == "reject"
            ):
                path.append(tiers[tiers.index(path[-1]) + 1])
            selected[key], paths[key] = path[-1], path
        choices[name], attempts[name] = selected, paths
    strategies = {}
    for name, selected in choices.items():
        result = metrics(grid, selected, tiers)
        paths = attempts.get(name, {key: [tier] for key, tier in selected.items()})
        cost = sum(sum(grid[key][t]["cost"] for t in path) for key, path in paths.items())
        escalated = sum(len(path) > 1 for path in paths.values())
        strategies[name] = {
            **result,
            "notional_cost": cost,
            "relative_cost": cost / sum(row[tiers[-1]]["cost"] for row in grid.values())
            if sum(row[tiers[-1]]["cost"] for row in grid.values())
            else None,
            "escalations": escalated,
            "escalation_rate": escalated / len(grid),
            "escalation_ci95": wilson(escalated, len(grid)),
        }
        categories = {}
        for category in sorted({record.category for record in records}):
            identities = {r.id for r in records if r.category == category}
            grouped_grid = {key: value for key, value in grid.items() if key in identities}
            grouped_choices = {key: tier for key, tier in selected.items() if key in identities}
            grouped_metrics = metrics(grouped_grid, grouped_choices, tiers)
            grouped_cost = sum(
                sum(grid[key][t]["cost"] for t in path)
                for key, path in paths.items()
                if key in identities
            )
            grouped_baseline = sum(row[tiers[-1]]["cost"] for row in grouped_grid.values())
            categories[category] = {
                **grouped_metrics,
                "notional_cost": grouped_cost,
                "relative_cost": grouped_cost / grouped_baseline if grouped_baseline else None,
            }
        strategies[name]["categories"] = categories
    detection: dict[str, list[tuple[bool, bool]]] = defaultdict(list)
    for record in records:
        for tier in tiers[:-1]:
            verdict = verdicts[record.id, tier]
            bad = not grid[record.id][tier]["pass"]
            caught = verdict.verdict == "reject"
            malformed = format_failure(
                record,
                texts[record.id, tier]["text"],
                texts[record.id, tier].get("finish_reason", "stop"),
            )
            kind = (
                "format_or_degeneration"
                if malformed
                else "well_formed_wrong"
                if bad
                else "verifier_passed"
            )
            for group in ("overall", "category:" + record.category, "failure_type:" + kind):
                detection[group].append((bad, caught))
    summary = {}
    for group, samples in detection.items():
        bad_count = sum(v[0] for v in samples)
        caught_count = sum(v[0] and v[1] for v in samples)
        false = sum(not v[0] and v[1] for v in samples)
        good = len(samples) - bad_count
        summary[group] = {
            "n": len(samples),
            "bad": bad_count,
            "caught": caught_count,
            "recall": caught_count / bad_count if bad_count else None,
            "recall_ci95": wilson(caught_count, bad_count),
            "false_rejects": false,
            "verifier_passed": good,
            "false_reject_rate": false / good if good else None,
            "false_reject_ci95": wilson(false, good),
            "missed_wrong_fraction": (bad_count - caught_count) / bad_count if bad_count else None,
        }
    return {
        "n": len(grid),
        "strategies": strategies,
        "detection": summary,
        "evaluator_version": evaluator.version,
        "real_results": "PENDING unless the input provenance identifies real collected outputs",
        "limitations": (
            "Quality evaluation is not a correctness guarantee. Synthetic fixture outcomes "
            "are not model quality measurements. Wilson intervals treat correlated synthetic "
            "prompts as independent. Well-formed wrong answers often escape deterministic "
            "checks; see missed_wrong_fraction. No LLM judge calls."
        ),
        "max_escalations": max_escalations,
    }


def fingerprint(corpus: Path, results: Path, models: Path, artifact: Path | None = None) -> str:
    def normalized(path: Path) -> bytes:
        return path.read_text(encoding="utf-8").replace("\r\n", "\n").encode()

    packages = Path(__file__).resolve().parents[1]
    source = b"".join(
        normalized(p)
        for name in ("quality", "routing")
        for p in sorted((packages / name).rglob("*"))
        if p.suffix in (".py", ".json")
    )
    return hashlib.sha256(
        normalized(corpus)
        + normalized(results)
        + normalized(models)
        + normalized(Path(__file__))
        + source
        + (normalized(artifact) if artifact else b"")
        + Evaluator().version.encode()
    ).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=Path("tests/fixtures/cascade/corpus.jsonl"))
    parser.add_argument(
        "--results", type=Path, default=Path("tests/fixtures/cascade/results.jsonl")
    )
    parser.add_argument("--models", type=Path, default=Path("tests/fixtures/cascade/models.yaml"))
    parser.add_argument("--out", type=Path, default=Path("eval/reports/cascade/dev.json"))
    parser.add_argument("--split", choices=("dev", "test"), default="dev")
    parser.add_argument(
        "--selection", type=Path, default=Path("eval/reports/cascade/selection.json")
    )
    parser.add_argument(
        "--test-receipt", type=Path, default=Path("eval/reports/cascade/test-receipt.json")
    )
    parser.add_argument("--max-escalations", type=int, choices=(0, 1, 2), default=1)
    parser.add_argument("--engine", choices=("rules", "ml"), default="rules")
    parser.add_argument("--artifact", type=Path)
    args = parser.parse_args()
    identity = {
        "fingerprint": fingerprint(args.corpus, args.results, args.models, args.artifact),
        "max_escalations": args.max_escalations,
        "engine": args.engine,
    }
    if args.split == "test":
        if json.loads(args.selection.read_text()) != identity:
            raise ValueError("Frozen DEV selection differs; do not tune on TEST")
        args.test_receipt.parent.mkdir(parents=True, exist_ok=True)
        with args.test_receipt.open("x", encoding="utf-8") as receipt:
            json.dump(identity, receipt)
    report = evaluate(
        subset(load(args.corpus), args.split),
        read_jsonl(args.results),
        ModelRegistry.load(args.models),
        max_escalations=args.max_escalations,
        engine=args.engine,
        artifact=args.artifact,
    )
    report["split"] = args.split
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    if args.split == "dev":
        args.selection.parent.mkdir(parents=True, exist_ok=True)
        args.selection.write_text(json.dumps(identity, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
