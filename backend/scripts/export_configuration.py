"""Export settings without reading the environment or serializing secret defaults."""

import argparse
import json
from pathlib import Path
from typing import Any

from app.core.config import Settings

OUTPUT = Path(__file__).resolve().parents[2] / "docs/configuration.md"


def describe(schema: dict[str, Any]) -> str:
    if "anyOf" in schema:
        return " or ".join(describe(option) for option in schema["anyOf"])
    if "enum" in schema:
        return " / ".join(str(option) for option in schema["enum"])
    kind = schema["type"]
    if kind == "array":
        return f"array of {describe(schema['items'])}"
    return str(kind)


def render() -> str:
    lines = [
        "# Gateway configuration",
        "",
        "Generated from backend settings and their nested health settings.",
        "Environment variables use the names below. Nested fields use a double underscore.",
        "Compose and deployment files can override these defaults.",
        "See [deployment](production-deployment.md) and [security](security.md)"
        " for operator guidance.",
        "",
        "| Environment variable | Type or choices | Default | Constraints |",
        "| --- | --- | --- | --- |",
    ]
    schema = Settings.model_json_schema()
    settings = dict(schema["properties"])
    health = settings.pop("health")
    health_schema = schema["$defs"][health["$ref"].rsplit("/", 1)[-1]]
    settings.update(
        (f"health__{name}", value) for name, value in health_schema["properties"].items()
    )
    for name, field in sorted(settings.items()):
        options = field.get("anyOf", [field])
        if any(option.get("format") == "password" for option in options):
            default = "redacted" if field.get("default") is not None else "unset (secret)"
            kind = "secret"
        elif name == "models_path":
            default = "backend/models.yaml (relative to the backend source)"
            kind = "path"
        elif field.get("format") == "path" and isinstance(field.get("default"), str):
            default = json.dumps(field["default"].replace("\\", "/"))
            kind = describe(field)
        else:
            default = json.dumps(field["default"]) if "default" in field else "required"
            kind = describe(field)
        constraints = ", ".join(
            f"{label} {option[key]}"
            for option in options
            for key, label in (
                ("minimum", ">="),
                ("maximum", "<="),
                ("exclusiveMinimum", ">"),
                ("exclusiveMaximum", "<"),
                ("pattern", "matches"),
            )
            if key in option
        )
        lines.append(f"| `{name.upper()}` | {kind} | `{default}` | {constraints} |")
    lines.extend(
        [
            "",
            "Cross-field validation requires sufficiently long admin and key-hash secrets outside",
            "development. The production profile also checks for distinct high-diversity secrets,",
            "rejects development database credentials, and disables request-body logging.",
            "",
        ]
    )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    expected = render()
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text(encoding="utf-8") != expected:
            raise SystemExit(
                "Configuration reference drift. Run python -m scripts.export_configuration"
            )
    else:
        OUTPUT.write_text(expected, encoding="utf-8")


if __name__ == "__main__":
    main()
