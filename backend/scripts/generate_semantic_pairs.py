"""Generate synthetic pairs. Every wording template belongs to exactly one split."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPLITS = ("train",) * 5 + ("dev",) * 2 + ("test",) * 3

# Each row is an independently written template family. Slot substitutions stay together.
TEMPLATES: dict[str, list[tuple[str, str]]] = {
    "changed_numbers": [
        ("Refund {n} dollars for {x}.", "Refund {m} dollars for {x}."),
        ("Set {x} retention to {n} days.", "Set {x} retention to {m} days."),
        ("List {n} uses of {x}.", "List {m} uses of {x}."),
        ("Limit {x} to {n} retries.", "Limit {x} to {m} retries."),
        ("Does {x} cost {n} euros?", "Does {x} cost {m} euros?"),
        ("Allocate {n} percent to {x}.", "Allocate {m} percent to {x}."),
        ("Find {x} above {n} points.", "Find {x} above {m} points."),
        ("Show {n} examples for {x}.", "Show {m} examples for {x}."),
        ("Buy {n} shares in {x}.", "Buy {m} shares in {x}."),
        ("Keep {n} copies of {x}.", "Keep {m} copies of {x}."),
    ],
    "changed_units": [
        ("Measure {x} in meters.", "Measure {x} in feet."),
        ("Wait {n} seconds for {x}.", "Wait {n} minutes for {x}."),
        ("Store {n} gigabytes for {x}.", "Store {n} megabytes for {x}."),
        ("Ship {n} kilograms of {x}.", "Ship {n} pounds of {x}."),
        ("Price {x} at {n} dollars.", "Price {x} at {n} euros."),
        ("Set {x} to {n} Celsius.", "Set {x} to {n} Fahrenheit."),
        ("Report {x} in miles.", "Report {x} in kilometers."),
        ("Give {x} {n} milligrams.", "Give {x} {n} grams."),
        ("Lease {x} for {n} months.", "Lease {x} for {n} years."),
        ("Sample {x} every {n} hours.", "Sample {x} every {n} days."),
    ],
    "changed_dates_times_versions": [
        ("Schedule {x} on Monday.", "Schedule {x} on Tuesday."),
        ("Install {x} version 1.2.", "Install {x} version 2.1."),
        ("Export {x} for 2024.", "Export {x} for 2025."),
        ("Start {x} at 09:00.", "Start {x} at 19:00."),
        ("Show {x} from January.", "Show {x} from February."),
        ("Renew {x} on 2025-03-01.", "Renew {x} on 2025-04-01."),
        ("Review {x} in Q1.", "Review {x} in Q2."),
        ("Use {x} release v3.0.", "Use {x} release v3.1."),
        ("End {x} at noon.", "End {x} at midnight."),
        ("Find {x} on Friday.", "Find {x} on Sunday."),
    ],
    "entity_swap": [
        ("Send {x} to Alice.", "Send {x} to Bob."),
        ("Is {x} sold in India?", "Is {x} sold in Canada?"),
        ("Explain {x} for Acme.", "Explain {x} for Zenith."),
        ("Can cats use {x}?", "Can dogs use {x}?"),
        ("Who owns {x} at Orion?", "Who owns {x} at Atlas?"),
        ("Find {x} for Paris.", "Find {x} for London."),
        ("Show {x} on Mars.", "Show {x} on Venus."),
        ("Does {x} support Redis?", "Does {x} support PostgreSQL?"),
        ("Describe {x} in Europe.", "Describe {x} in Africa."),
        ("Is {x} made by Delta?", "Is {x} made by Sigma?"),
    ],
    "role_order": [
        ("Move {x} from Alice to Bob.", "Move {x} from Bob to Alice."),
        ("Compare Atlas vs Orion for {x}.", "Compare Orion vs Atlas for {x}."),
        ("Copy {x} from East to West.", "Copy {x} from West to East."),
        ("Place {x} before Alpha then Beta.", "Place {x} before Beta then Alpha."),
        ("Convert {x} from JSON to YAML.", "Convert {x} from YAML to JSON."),
        ("Is Alice taller than Bob in {x}?", "Is Bob taller than Alice in {x}?"),
        ("Send {x} into Paris from Rome.", "Send {x} into Rome from Paris."),
        ("Prefer Alpha over Beta for {x}.", "Prefer Beta over Alpha for {x}."),
        ("Alice paid Bob for {x}.", "Bob paid Alice for {x}."),
        ("Translate {x} from English to Spanish.", "Translate {x} from Spanish to English."),
    ],
    "negation": [
        ("Delete {x}.", "Do not delete {x}."),
        ("Can I use {x}?", "Can I not use {x}?"),
        ("Include {x}.", "Never include {x}."),
        ("Run {x} with logging.", "Run {x} without logging."),
        ("Allow {x}.", "Do not allow {x}."),
        ("I can access {x}.", "I cannot access {x}."),
        ("Ship {x} today.", "Do not ship {x} today."),
        ("Show {x} for everyone.", "Show {x} for everyone except Alice."),
        ("Check {x} now.", "Check {x} unless offline."),
        ("The {x} is ready.", "The {x} is not ready."),
    ],
    "antonyms": [
        ("Increase {x}.", "Decrease {x}."),
        ("Enable {x}.", "Disable {x}."),
        ("Allow {x}.", "Deny {x}."),
        ("Is {x} safe?", "Is {x} unsafe?"),
        ("Include {x}.", "Exclude {x}."),
        ("Buy {x}.", "Sell {x}."),
        ("Return the largest {x}.", "Return the smallest {x}."),
        ("Accept {x}.", "Reject {x}."),
        ("Is {x} authorized?", "Is {x} unauthorized?"),
        ("Open {x}.", "Close {x}."),
    ],
    "qualifier": [
        ("Is {x} for adults?", "Is {x} for children?"),
        ("Explain {x} for beginners.", "Explain {x} for experts."),
        ("Is {x} free?", "Is {x} paid?"),
        ("Use {x} for personal work.", "Use {x} for business work."),
        ("Is {x} for men?", "Is {x} for women?"),
        ("Describe {x} for infants.", "Describe {x} for seniors."),
        ("Is {x} suitable during pregnancy?", "Is {x} suitable for adults?"),
        ("List public {x}.", "List private {x}."),
        ("Explain local {x}.", "Explain global {x}."),
        ("Find all {x}.", "Find some {x}."),
    ],
    "different_task": [
        ("Explain {x}.", "Implement {x}."),
        ("Describe {x}.", "Debug {x}."),
        ("Summarize {x}.", "Translate {x}."),
        ("List {x}.", "Compare {x}."),
        ("Write {x}.", "Fix {x}."),
        ("Convert {x}.", "Explain {x}."),
        ("Implement {x}.", "Debug {x}."),
        ("Compare {x}.", "Summarize {x}."),
        ("Translate {x}.", "List {x}."),
        ("Fix {x}.", "Describe {x}."),
    ],
    "language_api": [
        ("Implement {x} in Python.", "Implement {x} in JavaScript."),
        ("Debug {x} in Java.", "Debug {x} in Rust."),
        ("Explain {x} using Flask.", "Explain {x} using FastAPI."),
        ("Write {x} using requests.", "Write {x} using httpx."),
        ("Show {x} for REST.", "Show {x} for GraphQL."),
        ("Use GET for {x}.", "Use POST for {x}."),
        ("Build {x} in Go.", "Build {x} in Ruby."),
        ("Convert {x} to SQL.", "Convert {x} to pandas."),
        ("Implement {x} using /v1/chat.", "Implement {x} using /v2/chat."),
        ("Write {x} with NumPy.", "Write {x} with Polars."),
    ],
    "code_change": [
        ("Explain `{x} + 1`.", "Explain `{x} - 1`."),
        ("Debug `{x}[0]`.", "Debug `{x}[1]`."),
        ("Explain `if {x} > 0: pass`.", "Explain `if {x} < 0: pass`."),
        ("Fix `return {x}`.", "Fix `return not {x}`."),
        ("Describe `{x}.sort()`.", "Describe `{x}.reverse()`."),
        ("Review `{x} == None`.", "Review `{x} != None`."),
        ("Explain `await {x}()`.", "Explain `{x}()`."),
        ("Debug `for i in {x}: break`.", "Debug `for i in {x}: continue`."),
        ("Fix `{x}.get('a')`.", "Fix `{x}.get('b')`."),
        ("Explain `{x} and ready`.", "Explain `{x} or ready`."),
    ],
    "question_type": [
        ("Why does {x} fail?", "When does {x} fail?"),
        ("Where is {x}?", "What is {x}?"),
        ("Who created {x}?", "When was {x} created?"),
        ("How does {x} work?", "Why does {x} work?"),
        ("What does {x} cost?", "Who pays for {x}?"),
        ("When should {x} run?", "Where should {x} run?"),
        ("How much is {x}?", "How reliable is {x}?"),
        ("Who uses {x}?", "Why use {x}?"),
        ("Where did {x} start?", "When did {x} start?"),
        ("What is {x} used for?", "How is {x} implemented?"),
    ],
}

POSITIVES = [
    ("Explain {x}.", "Describe {x}."),
    ("How does {x} work?", "Explain how {x} works."),
    ("What is {x}?", "What does {x} mean?"),
    ("List the benefits of {x}.", "List the advantages of {x}."),
    ("How can I use {x}?", "How do I use {x}?"),
    ("Summarize {x} briefly.", "Give a brief summary of {x}."),
    ("Where can I find {x}?", "Where is {x} located?"),
    ("What causes {x}?", "Why does {x} happen?"),
    ("Write an example of {x}.", "Create an example of {x}."),
    ("How do I fix {x}?", "How can I repair {x}?"),
]
TOPICS = {
    "support": [
        "account recovery",
        "invoice delivery",
        "order tracking",
        "refund processing",
        "subscription renewal",
        "password reset",
    ],
    "knowledge": [
        "rain formation",
        "solar energy",
        "river erosion",
        "cloud formation",
        "seed growth",
        "ocean currents",
    ],
    "coding": [
        "binary search",
        "merge sort",
        "connection pooling",
        "input validation",
        "exception handling",
        "unit testing",
    ],
    "business": [
        "revenue forecasting",
        "inventory tracking",
        "sales reporting",
        "risk analysis",
        "cash flow",
        "demand planning",
    ],
}


def generate() -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []

    def add(category: str, templates: list[tuple[str, str]], topics: list[str], hit: bool) -> None:
        for index, (left, right) in enumerate(templates):
            group = f"{'paraphrase' if hit else category}-{index:02}"
            for seed, topic in enumerate(topics):
                slots = {"x": topic, "n": 10 + seed, "m": 20 + seed}
                rows.append(
                    {
                        "id": f"{category}-{index:02}-{seed:02}",
                        "group_id": group,
                        "text_a": left.format(**slots),
                        "text_b": right.format(**slots),
                        "should_hit": hit,
                        "category": category,
                        "split": SPLITS[index],
                    }
                )

    for category, templates in TEMPLATES.items():
        add(category, templates, ["ledger", "portal", "report", "worker"], False)
    for domain, topics in TOPICS.items():
        add(f"paraphrase_{domain}", POSITIVES, topics, True)
    easy = [
        (f"Explain {{x}} in context {i}.", f"How do volcanoes erupt in scenario {i}?")
        for i in range(10)
    ]
    add("unrelated", easy, [topic for topics in TOPICS.values() for topic in topics][:8], False)
    return rows


if __name__ == "__main__":
    output = ROOT / "eval" / "semantic_pairs.jsonl"
    output.parent.mkdir(exist_ok=True)
    output.write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in generate()),
        encoding="utf-8",
        newline="\n",
    )
