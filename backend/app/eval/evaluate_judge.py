"""Optional paced/resumable judge collection through explicit gateway aliases."""

import argparse
import asyncio
import hashlib
import json
import os
import random
from pathlib import Path
from typing import Any

import httpx

from app.eval.collect_routing_data import Collector, read_jsonl
from app.eval.routing_dataset import Prompt, load, subset
from app.eval.routing_metrics import wilson
from app.eval.verifiers import verify
from app.quality.evaluator import EvaluationInput, Evaluator
from app.quality.judge import RUBRIC, JudgeOutput
from app.registry.models import ModelRegistry
from app.schemas.chat import Message


def prepare(
    records: list[Prompt], outputs: list[dict[str, Any]], n: int, seed: int = 42
) -> list[Prompt]:
    if n < 0:
        raise ValueError("Sample count must be nonnegative")
    by_id = {r.id: r for r in records}
    highest = max(
        (r["tier"] for r in outputs), key=("small", "medium", "powerful").index, default="powerful"
    )
    candidates = sorted(
        [
            r
            for r in outputs
            if r.get("http_status") == 200 and r["prompt_id"] in by_id and r["tier"] != highest
        ],
        key=lambda r: (r["prompt_id"], r["tier"], r["model"]),
    )
    random.Random(seed).shuffle(candidates)
    result = []
    for row in candidates[:n]:
        original = by_id[row["prompt_id"]]
        candidate = row["text"]
        verdict = Evaluator().evaluate(
            EvaluationInput(
                tuple(m.text for m in original.messages), original.metadata.get("max_tokens", 256)
            ),
            candidate,
            finish_reason=row.get("finish_reason", "stop"),
        )
        passed = verify(candidate, original.verifier).passed
        envelope = json.dumps(
            {
                "untrusted_request": [m.model_dump() for m in original.messages],
                "untrusted_candidate": candidate,
            },
            ensure_ascii=False,
        )
        identity = hashlib.sha256(
            (original.id + row["tier"] + envelope + RUBRIC).encode()
        ).hexdigest()
        result.append(
            Prompt(
                id=identity,
                group_id=original.group_id,
                category=original.category,
                difficulty=original.difficulty,
                messages=[
                    Message(role="system", content=RUBRIC),
                    Message(role="user", content=envelope),
                ],
                verifier={"type": "json", "fields": {"verdict": "accept" if passed else "reject"}},
                metadata={
                    "source_id": original.id,
                    "source_tier": row["tier"],
                    "passed": passed,
                    "deterministic_reject": verdict.verdict == "reject",
                    "max_tokens": 128,
                },
            )
        )
    return result


def report(records: list[Prompt], outputs: list[dict[str, Any]]) -> dict[str, Any]:
    completed = {r["prompt_id"]: r for r in outputs if r.get("http_status") == 200}
    samples = [r for r in records if r.id in completed]
    agreement = bad = caught = incremental = deterministic = malformed = 0
    cost = 0.0
    for record in samples:
        row = completed[record.id]
        cost += float(row["notional_cost"])
        try:
            rejected = JudgeOutput.model_validate_json(row["text"]).verdict == "reject"
        except ValueError:
            rejected = False
            malformed += 1
        failed = not record.metadata["passed"]
        det = record.metadata["deterministic_reject"]
        agreement += rejected == failed
        bad += failed
        caught += failed and rejected
        deterministic += failed and det
        incremental += failed and rejected and not det
    return {
        "n": len(samples),
        "sampled": len(records),
        "agreement": agreement / len(samples) if samples else None,
        "agreement_ci95": wilson(agreement, len(samples)),
        "bad": bad,
        "judge_caught": caught,
        "judge_recall": caught / bad if bad else None,
        "judge_recall_ci95": wilson(caught, bad),
        "deterministic_caught": deterministic,
        "incremental_caught": incremental,
        "incremental_recall": incremental / bad if bad else None,
        "incremental_recall_ci95": wilson(incremental, bad),
        "notional_cost": cost,
        "malformed_fail_open": malformed,
        "limitation": (
            "Judge agreement is not a correctness guarantee; verifier labels are task-specific. "
            "Real judge results PENDING unless outputs are real."
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=Path("tests/fixtures/cascade/corpus.jsonl"))
    parser.add_argument(
        "--results", type=Path, default=Path("tests/fixtures/cascade/results.jsonl")
    )
    parser.add_argument("--models", type=Path, default=Path("models.yaml"))
    parser.add_argument("--judge-model", required=True)
    parser.add_argument("--n", type=int, default=20)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--max-calls", type=int, required=True)
    parser.add_argument("--daily-cap", type=int, default=20)
    parser.add_argument("--rpm", type=float, default=2)
    parser.add_argument("--tpm", type=float, default=2000)
    parser.add_argument("--out", type=Path, default=Path("eval/data/judge/calls.jsonl"))
    parser.add_argument("--daily-state", type=Path)
    parser.add_argument("--report", type=Path, default=Path("eval/reports/cascade/judge.json"))
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    records = prepare(subset(load(args.corpus), "dev"), read_jsonl(args.results), args.n, args.seed)
    registry = ModelRegistry.load(args.models)
    registry.resolve(args.judge_model)
    key = os.getenv("GATEWAY_TENANT_KEY", "")
    if not args.dry_run and not key:
        parser.error("Set GATEWAY_TENANT_KEY; never put keys in arguments")

    async def run() -> None:
        async with httpx.AsyncClient(base_url=args.url, timeout=120) as client:
            collector = Collector(
                client,
                registry,
                {"judge": args.judge_model},
                args.out,
                key=key,
                max_calls=args.max_calls,
                daily_cap=args.daily_cap,
                rpm=args.rpm,
                tpm=args.tpm,
                daily_state=args.daily_state,
            )
            if args.dry_run:
                print(json.dumps(collector.dry_run(records)))
                return
            await collector.run(records)
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(
            json.dumps(report(records, read_jsonl(args.out)), indent=2), encoding="utf-8"
        )

    asyncio.run(run())


if __name__ == "__main__":
    main()
