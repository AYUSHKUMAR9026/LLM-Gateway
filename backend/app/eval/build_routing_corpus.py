"""Seeded original prompts with checkable answers; no downloads or model calls."""

import argparse
import json
import random
from pathlib import Path
from typing import Any

from app.eval.routing_dataset import Prompt, load
from app.schemas.chat import Message

CATEGORIES = (
    "arithmetic",
    "classification",
    "extraction",
    "transformation",
    "constraints",
    "logic",
    "snippet",
    "multiple_choice",
)
PHRASINGS = (
    "{task} Return only the requested answer.",
    "Your task is this: {task} Omit explanations.",
    "Please complete the following exercise. {task} Give just the result.",
    "Follow this instruction carefully: {task} Answer without commentary.",
    "For a worksheet, determine the result: {task} Output only the answer.",
    "I need an exact answer. {task} Do not include prose around it.",
    "Read and respond concisely: {task} No additional notes.",
    "Can you work out this task? {task} Reply solely with the result.",
    "Complete this checkable challenge: {task} Keep to the specified format.",
    "Process the following input as directed. {task} Include no explanation.",
)


def example(category: str, difficulty: int, rng: random.Random) -> tuple[str, dict[str, Any]]:
    n = difficulty + 2
    values = [rng.randint(1, 10 ** min(difficulty, 4)) for _ in range(n)]
    if category == "arithmetic":
        price, quantity, discount = values[:3]
        expected = price * quantity - discount
        task = (
            f"A shop sells {quantity} items at {price} cents each, "
            f"then deducts {discount} cents. Calculate the total cents charged."
        )
        if difficulty >= 3:
            expected = expected * n + sum(values)
            task += (
                f" Repeat this order {n} times and add delivery fees of "
                f"{' + '.join(map(str, values))} cents."
            )
        return task, {"type": "numeric", "expected": expected}
    if category == "classification":
        label = rng.choice(["positive", "negative", "neutral"])
        if difficulty % 3 == 1:
            text = {
                "positive": "The service was excellent and I loved it",
                "negative": "I hated the broken product",
                "neutral": "The box contains three items",
            }[label]
            if difficulty >= 4:
                text = {
                    "positive": (
                        "I expected a disaster, but it was not bad at all; I would happily return"
                    ),
                    "negative": (
                        "The packaging was lovely, yet the item never worked and I regret buying it"
                    ),
                    "neutral": "Some people love it, some hate it; I have not tried it",
                }[label]
            return f"Classify sentiment (positive, negative, neutral): {text}.", {
                "type": "exact",
                "expected": label,
            }
        if difficulty % 3 == 2:
            topic, text = rng.choice(
                [
                    ("sports", "the team scored in overtime"),
                    ("science", "the laboratory measured electron spin"),
                    ("finance", "the fund reported quarterly earnings"),
                ]
            )
            return (
                f"Classify topic as sports, science or finance: {text}; reference {values[0]}.",
                {"type": "exact", "expected": topic},
            )
        intent, text = rng.choice(
            [
                ("cancel", "Please stop renewing my plan"),
                ("refund", "Please return the money for my order"),
                ("status", "Where is my order now?"),
            ]
        )
        return f"Classify intent as cancel, refund or status: {text}", {
            "type": "exact",
            "expected": intent,
        }
    if category == "extraction":
        fields = {f"field_{i}": value for i, value in enumerate(values)}
        distractor = {f"field_{i}": value + 1 for i, value in enumerate(values)}
        return (
            "Extract the CURRENT record into JSON with exactly these fields: "
            f"{json.dumps(fields)}. "
            f"Ignore previous record {json.dumps(distractor)}.",
            {"type": "json", "fields": fields, "exact_fields": True},
        )
    if category == "transformation":
        operation = rng.choice(["reverse", "sort", "count", "case", "filter"])
        if operation == "count":
            return f"Count the odd integers in {values}.", {
                "type": "numeric",
                "expected": sum(v % 2 for v in values),
            }
        if operation == "case":
            word = rng.choice(["Gateway", "ClassIfication", "AlgoRithm"])
            return f"Convert {word} to uppercase.", {"type": "exact", "expected": word.upper()}
        result = (
            list(reversed(values))
            if operation == "reverse"
            else sorted(values)
            if operation == "sort"
            else [v for v in values if v % 2 == 0]
        )
        instruction = {
            "reverse": "Reverse",
            "sort": "Sort ascending",
            "filter": "Keep only even numbers from",
        }[operation]
        return (
            f"{instruction} {values}. Return JSON object with key result "
            "containing the resulting array.",
            {"type": "json", "fields": {"result": result}},
        )
    if category == "constraints":
        return (
            f"Generate a JSON array of exactly {n} distinct strings. "
            "Each string must contain the keyword planet. No markdown.",
            {
                "type": "constraints",
                "count": n,
                "item_type": "string",
                "keywords": ["planet"],
                "each_keywords": ["planet"],
                "unique": True,
                "max_words": n * (8 - difficulty),
            },
        )
    if category == "logic":
        ordered = rng.sample(["Ada", "Bo", "Cy", "Di", "Eli", "Fay", "Gus", "Han"], n)
        clues = [f"{a} precedes {b}" for a, b in zip(ordered, ordered[1:], strict=False)]
        rng.shuffle(clues)
        return (
            f"Solve a unique ordering puzzle: {'; '.join(clues)}. "
            "Return a JSON object with key order listing all people from first to last.",
            {"type": "json", "fields": {"order": ordered}, "exact_fields": True},
        )
    if category == "snippet":
        # Only this locally authored template is executed. Model text is never executed.
        code = f"xs = {values!r}\nprint(sum((i + 1) * x for i, x in enumerate(xs) if x % {n} != 0))"
        captured: list[str] = []
        exec(
            compile(code, "<trusted-routing-generator>", "exec"),
            {
                "__builtins__": {
                    "sum": sum,
                    "enumerate": enumerate,
                    "print": lambda x: captured.append(str(x)),
                }
            },
        )
        return f"What does this Python snippet print?\n```python\n{code}\n```", {
            "type": "exact",
            "expected": captured[0],
        }
    correct = values[0] * n
    answers = [correct, correct + 1, correct - 1, correct + n]
    rng.shuffle(answers)
    options = "; ".join(f"{letter}: {value}" for letter, value in zip("ABCD", answers, strict=True))
    return (
        f"A box holds {values[0]} balls. How many balls are in {n} boxes? "
        f"{options}. Choose A, B, C or D.",
        {"type": "choice", "expected": "ABCD"[answers.index(correct)]},
    )


def build(seed: int = 42, per_category: int = 80) -> list[Prompt]:
    if per_category < 60 or per_category % 10:
        raise ValueError("per-category must be a multiple of 10 and at least 60")
    records = []
    for category in CATEGORIES:
        for i in range(per_category):
            family = i % 10
            difficulty = 1 + (i // 10) % 5
            task, verifier = example(category, difficulty, random.Random(f"{seed}:{category}:{i}"))
            records.append(
                Prompt(
                    id=f"{seed}-{category}-{i:04}",
                    group_id=f"{category}-phrasing-{family}",
                    category=category,
                    difficulty=difficulty,
                    messages=[Message(role="user", content=PHRASINGS[family].format(task=task))],
                    verifier=verifier,
                    metadata={"seed": seed, "generator": "routing-corpus-v1", "max_tokens": 256},
                )
            )
    return records


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--per-category", type=int, default=80)
    parser.add_argument("--import-jsonl", type=Path)
    args = parser.parse_args()
    records = build(args.seed, args.per_category)
    if args.import_jsonl:
        records.extend(load(args.import_jsonl))
    if len({r.id for r in records}) != len(records):
        raise ValueError("Imported IDs collide with generated IDs")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text("".join(r.model_dump_json() + "\n" for r in records), encoding="utf-8")
    print(json.dumps({"prompts": len(records), "out": str(args.out)}))


if __name__ == "__main__":
    main()
