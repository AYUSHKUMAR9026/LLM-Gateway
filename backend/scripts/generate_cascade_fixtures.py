"""Synthetic cascade fixtures from the Phase 8 generator; no provider calls."""

import json
from pathlib import Path

from app.eval.build_routing_corpus import build
from app.routing.features import TIERS


def main() -> None:
    destination = Path("tests/fixtures/cascade")
    destination.mkdir(parents=True, exist_ok=True)
    groups = set()
    records = []
    for record in build():
        if record.group_id not in groups:
            records.append(record)
            groups.add(record.group_id)
    (destination / "corpus.jsonl").write_text(
        "\n".join(r.model_dump_json() for r in records) + "\n", encoding="utf-8"
    )
    rows = []
    for i, record in enumerate(records):
        spec = record.verifier
        correct = (
            json.dumps(spec["fields"])
            if spec["type"] == "json"
            else json.dumps([f"planet{n}" for n in range(spec["count"])])
            if spec["type"] == "constraints"
            else str(spec["expected"])
        )
        for j, tier in enumerate(TIERS):
            text = correct
            if j == 0 and i % 3:
                text = (
                    "",
                    "loop " * 100,
                    "{bad json",
                    "42",
                    "negative",
                    "plausible but incorrect",
                )[i % 6]
            elif j == 1 and i % 7 == 0:
                text = "plausible but incorrect"
            rows.append(
                {
                    "prompt_id": record.id,
                    "tier": tier,
                    "model": tier,
                    "http_status": 200,
                    "finish_reason": "stop",
                    "text": text,
                    "notional_cost": str(j + 1),
                    "provenance": "synthetic fixture; fabricated outputs, not model measurements",
                }
            )
    (destination / "results.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )
    (destination / "models.yaml").write_text(
        json.dumps(
            {
                "models": [
                    {
                        "name": tier,
                        "provider": "mock",
                        "upstream_model": tier,
                        "tier": tier,
                        "context_window": 32000,
                        "enabled": True,
                        "input_price_per_1m": j + 1,
                        "output_price_per_1m": j + 1,
                        "supports_tools": True,
                        "supports_json_mode": True,
                    }
                    for j, tier in enumerate(TIERS)
                ]
            },
            indent=2,
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
