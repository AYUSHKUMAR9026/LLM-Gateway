"""Experimental semantic diagnostics on the existing development safety split."""

import argparse
import asyncio
import hashlib
import os
from collections import Counter
from pathlib import Path

import httpx

from app.eval.dataset import Pair, load_tuning
from app.main import create_app
from scripts.performance import REPORTS, SEED, WorkItem, evidence, percentiles, trace, write_json
from scripts.performance_http import (
    CONTAINER,
    MODES,
    Upstream,
    benchmark_configuration,
    records,
    sample,
    serve,
    setup,
)
from scripts.performance_load import resource_sample


def select_examples(path: Path, per_category: int) -> list[Pair]:
    examples = []
    groups: set[str] = set()
    seen: Counter[str] = Counter()
    for pair in load_tuning(path, "dev"):
        if seen[pair.category] < per_category and pair.group_id not in groups:
            examples.append(pair)
            seen[pair.category] += 1
            groups.add(pair.group_id)
    return examples


async def run(dataset: Path, per_category: int, output: Path) -> None:
    examples = select_examples(dataset, per_category)
    report = evidence(
        "semantic-cache-experimental",
        "B" if CONTAINER else "A",
        {
            "mock_latency_ms": 50,
            "embedder": "fake",
            "split": "dev",
            "requests_per_pair": 2,
            "synthetic_exact_repeats": 2,
            "additional_time_sensitive_controls": 2,
            "safety_qualification": "prior frozen test evidence, 3/144 hard negatives, target 1%",
            "concurrency": 1,
            "seed": SEED,
        },
    )
    if CONTAINER:
        report.update(
            commit=os.environ["PERFORMANCE_COMMIT"],
            tracked_tree_clean=os.environ.get("PERFORMANCE_TREE_CLEAN") == "1",
        )
    report["dataset"] = {
        "source": "backend/eval/semantic_pairs.jsonl",
        "sha256": hashlib.sha256(await asyncio.to_thread(dataset.read_bytes)).hexdigest(),
        "categories": dict(Counter(pair.category for pair in examples)),
        "groups": [pair.group_id for pair in examples],
    }
    report["trials"] = []
    template = trace(SEED, "exact-0", 1)[0]
    inputs = [(p.id, p.category, p.text_a, p.text_b, p.should_hit) for p in examples]
    inputs.extend(
        [
            ("exact-1", "exact_repeat", "Describe a cat.", "Describe a cat.", True),
            (
                "exact-2",
                "exact_repeat",
                "Summarize the text about apples.",
                "Summarize the text about apples.",
                True,
            ),
            (
                "fresh-1",
                "time_sensitive",
                "What is the current weather in Delhi?",
                "What is the current weather in Delhi?",
                False,
            ),
            (
                "fresh-2",
                "time_sensitive",
                "Give the latest news today.",
                "What are today's latest news headlines?",
                False,
            ),
        ]
    )
    with benchmark_configuration() as config:
        mock = Upstream(50)
        async with serve(mock.app()) as upstream:
            config.openai_base_url = upstream + "/v1"
            app = create_app(config)
            async with (
                serve(app) as url,
                httpx.AsyncClient(base_url=url, trust_env=False) as client,
            ):
                (await client.get("/readyz")).raise_for_status()
                report["configuration"]["similarity_threshold"] = config.cache_similarity_threshold
                report["resource_before"] = await resource_sample(app)
                for pair_id, category, source, query, should_hit in inputs:
                    tenants, keys = await setup(app, client, MODES["semantic-experimental"], ("a",))
                    seed: WorkItem = {**template, "prompt": source}
                    probe: WorkItem = {**template, "prompt": query}
                    seeded = await sample(client, seed, "powerful", keys["a"])
                    await app.state.cache.flush()
                    measured = await sample(client, probe, "powerful", keys["a"])
                    accounting = await records(app, tenants, [measured])
                    report["trials"].append(
                        {
                            "pair": pair_id,
                            "category": category,
                            "expected_hit": should_hit,
                            "seed_success": seeded["valid_response"],
                            "probe": measured,
                            "accounting": accounting,
                        }
                    )
                    write_json(output, report)
                report["cache_performance"] = app.state.cache.performance(raw=True)
                report["resource_after"] = await resource_sample(app)
    valid = [
        row for row in report["trials"] if row["seed_success"] and row["probe"]["valid_response"]
    ]
    eligible_tests = [
        row for row in valid if row["category"] not in {"exact_repeat", "time_sensitive"}
    ]
    negatives = [row for row in eligible_tests if not row["expected_hit"]]
    positives = [row for row in eligible_tests if row["expected_hit"]]
    report["outcomes"] = {
        "total_pairs": len(inputs),
        "successful_pairs": len(valid),
        "false_hits_dev": sum(
            row["probe"].get("cache_status") == "hit_semantic" for row in negatives
        ),
        "dev_negative_denominator": len(negatives),
        "missed_semantic_matches_dev": sum(
            row["probe"].get("cache_status") != "hit_semantic" for row in positives
        ),
        "dev_positive_denominator": len(positives),
        "cache_status": dict(Counter(row["probe"].get("cache_status", "unset") for row in valid)),
        "probe_latency_ms": percentiles([row["probe"]["elapsed_ms"] for row in valid]),
    }
    write_json(output, report)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "eval/semantic_pairs.jsonl",
    )
    parser.add_argument("--per-category", type=int, choices=range(1, 13), default=2)
    parser.add_argument("--output", type=Path, default=REPORTS / "raw" / "semantic-dev.json")
    args = parser.parse_args()
    asyncio.run(run(args.dataset, args.per_category, args.output))


if __name__ == "__main__":
    main()
