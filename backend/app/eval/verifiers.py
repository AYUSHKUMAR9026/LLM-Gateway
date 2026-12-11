"""Deterministic output checks. Never execute model-generated text."""

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class Verification:
    passed: bool
    reason: str
    strength: Literal["strong", "weak"]


def normalize(text: str) -> str:
    return " ".join(text.casefold().split())


def reject_constant(value: str) -> None:
    raise ValueError("Non-JSON numeric constant: " + value)


def parse_json(text: str) -> Any:
    return json.loads(text, parse_constant=reject_constant)


def verify(text: str, spec: dict[str, Any]) -> Verification:
    kind = spec["type"]
    strength: Literal["strong", "weak"] = "weak" if kind in ("regex", "constraints") else "strong"
    passed = False
    reason = "mismatch"
    try:
        if kind == "exact":
            passed = normalize(text) == normalize(str(spec["expected"]))
        elif kind == "numeric":
            value = float(text.strip().replace(",", ""))
            passed = math.isfinite(value) and math.isclose(
                value,
                float(spec["expected"]),
                rel_tol=0,
                abs_tol=float(spec.get("tolerance", 1e-8)),
            )
        elif kind == "choice":
            match = re.fullmatch(r"\s*(?:answer\s*:\s*)?\(?([A-D])\)?[.\s]*", text, re.I)
            passed = match is not None and match[1].upper() == spec["expected"]
        elif kind == "json":
            data = parse_json(text)
            expected = spec.get("fields", {})
            passed = isinstance(data, dict) and all(
                key in data
                and json.dumps(data[key], sort_keys=True) == json.dumps(value, sort_keys=True)
                for key, value in expected.items()
            )
            if spec.get("exact_fields"):
                passed = passed and set(data) == set(expected)
        elif kind == "constraints":
            words = text.split()
            passed = (
                all(word.casefold() in text.casefold() for word in spec.get("keywords", []))
                and len(words) >= spec.get("min_words", 0)
                and len(words) <= spec.get("max_words", 100000)
            )
            if "count" in spec:
                items = parse_json(text)
                passed = (
                    passed
                    and isinstance(items, list)
                    and len(items) == spec["count"]
                    and all(
                        isinstance(item, spec_type(spec.get("item_type", "string")))
                        for item in items
                    )
                )
            if spec.get("unique"):
                passed = passed and len(set(items)) == len(items)
            if spec.get("each_keywords"):
                passed = passed and all(
                    all(word.casefold() in item.casefold() for word in spec["each_keywords"])
                    for item in items
                )
        elif kind == "regex":
            # Specs are trusted local input, never supplied by model output.
            passed = re.fullmatch(spec["pattern"], text.strip()) is not None
        elif kind == "schema":
            from jsonschema import Draft202012Validator
            from jsonschema.exceptions import SchemaError

            schema = spec["schema"]
            # Disable remote references: verifiers and tooling must remain file-only.
            if any(key in json.dumps(schema) for key in ("$ref", "$dynamicRef", "$recursiveRef")):
                return Verification(False, "schema_references_not_supported", "weak")
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError:
                return Verification(False, "invalid_schema", "weak")
            passed = Draft202012Validator(schema).is_valid(parse_json(text))
        else:
            return Verification(False, "unknown_verifier", "weak")
    except (ValueError, TypeError, KeyError, OverflowError):
        reason = "parse_error"
    return Verification(passed, "pass" if passed else reason, strength)


def spec_type(name: str) -> type[str] | type[int]:
    return int if name == "integer" else str
