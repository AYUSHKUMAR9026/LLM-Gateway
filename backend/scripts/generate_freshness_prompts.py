"""Original synthetic prompts. Group templates, never individual variants, are split."""

import json
from pathlib import Path
from typing import Any

OUTPUT = Path(__file__).resolve().parents[1] / "eval" / "freshness_prompts.jsonl"
SLOTS = ("London", "Delhi", "Lima", "Oslo", "Paris")
# Every row is (volatile, semi_volatile, tricky stable). No classifier is imported here.
GROUPS = (
    (
        "What is the weather in {slot}?",
        "What are the latest books about {slot}?",
        "Explain electrical current to a student in {slot}.",
    ),
    (
        "Show stock prices for the {slot} exchange.",
        "Describe current museums in {slot}.",
        "Explain alternating current for a {slot} engineering course.",
    ),
    (
        "Give the exchange rate for a visitor to {slot}.",
        "What are recent research topics in {slot}?",
        "Sort the latest row from a SQL table called {slot}.",
    ),
    (
        "What is happening today in {slot}?",
        "List upcoming festivals in {slot}.",
        "Create a date column in SQL for the {slot} table.",
    ),
    (
        "Show traffic around {slot}.",
        "What is trending in {slot}?",
        "Explain this code: `now = 3` in the {slot} module.",
    ),
    (
        "Find hotel availability in {slot}.",
        "Describe this week's lectures in {slot}.",
        "What does `print('today')` do in {slot}'s exercise?",
    ),
    (
        "What are the headlines in {slot}?",
        "Find exhibitions this month in {slot}.",
        "Describe the history of {slot} in 2026.",
    ),
    (
        "What should I visit tonight in {slot}?",
        "Which films are newest in {slot}?",
        "Explain ocean current patterns near {slot}.",
    ),
    (
        "Show live scores for {slot} teams.",
        "Describe {slot}'s next month of events.",
        "What is a current pointer in a linked list named {slot}?",
    ),
    (
        "Give crypto prices for someone in {slot}.",
        "Who won {slot}'s awards last year?",
        "How do I select the latest timestamp in a table called {slot}?",
    ),
    (
        "What is currently happening in {slot}?",
        "What is the latest version of {slot}'s software?",
        "Explain direct current in the {slot} classroom.",
    ),
    (
        "What events are on right now in {slot}?",
        "Who is the current director of {slot}'s museum?",
        "Get the latest record from table {slot} using SQL.",
    ),
    (
        "What is the flight status for {slot}?",
        "Describe {slot}'s calendar this year.",
        "Write a fictional story set in {slot} in 2027.",
    ),
    (
        "Find news about {slot}.",
        "Summarize {slot}'s recent university publications.",
        "In {slot}'s code, explain the current variable.",
    ),
    (
        "Show weather forecast for {slot}.",
        "List last week's books sold in {slot}.",
        "Explain SQL's latest value selection for table {slot}.",
    ),
    (
        "Are there available seats on the {slot} train?",
        "What are {slot}'s upcoming concerts?",
        "Explain this fenced code from {slot}: ```python\nnow = 'today'\n```",
    ),
    (
        "What is {slot}'s currency rate at the moment?",
        "Describe the newest restaurants in {slot}.",
        "What is a current node in a tree for {slot}'s class?",
    ),
    (
        "What happened this morning in {slot}?",
        "What is the current mayor of {slot} known for?",
        "Explain electrical current density for {slot}'s students.",
    ),
    (
        "Show real-time data for {slot} buses.",
        "Which projects will {slot} start next year?",
        "Parse a dataset with the example year 2025 for {slot}.",
    ),
    (
        "Give bitcoin prices as of today in {slot}.",
        "What are the latest developments in {slot}?",
        "Explain the history of {slot} before 2027.",
    ),
)


def generate() -> list[dict[str, Any]]:
    rows = []
    for group, templates in enumerate(GROUPS):
        split = "train" if group < 10 else "dev" if group < 14 else "test"
        for label, template in zip(("volatile", "semi_volatile", "stable"), templates, strict=True):
            for variant, slot in enumerate(SLOTS):
                rows.append(
                    {
                        "id": f"fresh-{group:02}-{label}-{variant}",
                        "group_id": f"fresh-{group:02}",
                        "split": split,
                        "label": label,
                        "prompt": template.format(slot=slot),
                        "tricky": label == "stable",
                    }
                )
    return rows


def main() -> None:
    OUTPUT.write_text(
        "".join(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n" for row in generate()),
        encoding="utf-8",
        newline="\n",
    )


if __name__ == "__main__":
    main()
