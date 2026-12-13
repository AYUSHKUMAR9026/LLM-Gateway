"""Export the committed schema, or check drift without connecting to any services."""

import argparse
import json
from pathlib import Path

from app.main import create_app

SCHEMA = Path(__file__).resolve().parents[2] / "docs/openapi.json"


def rendered_schema() -> str:
    return json.dumps(create_app().openapi(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    expected = rendered_schema()
    if args.check:
        if not SCHEMA.exists() or SCHEMA.read_text(encoding="utf-8") != expected:
            parser.exit(
                1,
                "OpenAPI drift: run python -m scripts.export_openapi "
                "and commit docs/openapi.json.\n",
            )
        print("OpenAPI schema is up to date.")
    else:
        SCHEMA.parent.mkdir(parents=True, exist_ok=True)
        SCHEMA.write_text(expected, encoding="utf-8", newline="\n")
        print(f"Saved {SCHEMA}")


if __name__ == "__main__":
    main()
