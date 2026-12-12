"""CPU-only bounded heuristics, not a correctness oracle.

Inputs contain client messages/parameters and candidate response metadata only.
No corpus IDs, verifier specifications, labels or expected answers are accepted.
"""

import ast
import json
import math
import re
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from jsonschema import Draft202012Validator

from app.quality.arithmetic import compute, extract_expression

RULES = json.loads((Path(__file__).parent / "data" / "checks_v1.json").read_text())
EVALUATOR_VERSION: str = RULES["version"]
Status = Literal["pass", "fail", "skipped"]
Severity = Literal["hard", "soft"]
Verdict = Literal["accept", "reject", "uncertain"]
CHECKS = (
    "empty",
    "truncation",
    "degeneration",
    "language",
    "refusal",
    "structured",
    "constraints",
    "task",
    "arithmetic",
    "plausibility",
)


@dataclass(frozen=True)
class EvaluationInput:
    messages: tuple[str, ...]
    max_tokens: int | None = None
    response_format: dict[str, Any] | None = None


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    severity: Severity
    reason: str


@dataclass(frozen=True)
class QualityVerdict:
    verdict: Verdict
    score: float
    checks: tuple[CheckResult, ...]
    evaluator_version: str
    latency_us: int

    @property
    def failed_checks(self) -> list[str]:
        return [c.name + ":" + c.reason for c in self.checks if c.status == "fail"]


def strip_fence(text: str) -> str:
    match = re.fullmatch(r"\s*```(?:json)?\s*\n(.*?)\n```\s*", text, re.DOTALL | re.I)
    return match[1].strip() if match else text.strip()


def parse_json(text: str) -> Any:
    # Depth cap prevents recursion exhaustion. Braces inside strings may overcount
    # and conservatively skip deep documents, never execute their content.
    depth = maximum = 0
    for char in text:
        if char in "[{":
            depth += 1
            maximum = max(maximum, depth)
        elif char in "]}":
            depth -= 1
    if maximum > 32:
        raise ValueError("json_depth")
    return json.loads(text, parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))


def safe_schema(schema: Any) -> bool:
    # No network resolution, regex evaluation or combinatorial schema expansion.
    pending = [schema]
    nodes = 0
    while pending:
        item = pending.pop()
        nodes += 1
        if nodes > 256:
            return False
        if isinstance(item, dict):
            if set(item) & {
                "$ref",
                "$dynamicRef",
                "pattern",
                "patternProperties",
                "allOf",
                "anyOf",
                "oneOf",
                "not",
                "if",
                "then",
                "else",
                "uniqueItems",
                "format",
            }:
                return False
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)
    return True


def constraints(prompt: str, text: str) -> tuple[bool, bool]:
    results: list[bool] = []
    lower = prompt.lower()
    for match in re.finditer(r"\bexactly (\d{1,3}) (?:bullet points|items)\b", lower):
        results.append(len(re.findall(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+\S", text)) == int(match[1]))
    for match in re.finditer(r"\bat most (\d{1,3}) (words|sentences)\b", lower):
        count = (
            len(text.split())
            if match[2] == "words"
            else len(re.findall(r"[^.!?]+(?:[.!?]+|$)", text.strip()))
        )
        results.append(count <= int(match[1]))
    if re.search(r"\banswer only yes or no\b", lower):
        results.append(text.strip().lower() in ("yes", "no"))
    options = re.search(r"\banswer with one of: ([\w -]+(?:, [\w -]+)+)\.?$", lower)
    if options:
        results.append(text.strip().lower() in [v.strip() for v in options[1].split(",")])
    for match in re.finditer(
        r'\b(must include|must avoid) (?:the )?(?:keyword|word) ["\']([^"\'\n]{1,80})["\']', lower
    ):
        found = bool(re.search(r"(?<!\w)" + re.escape(match[2]) + r"(?!\w)", text.lower()))
        results.append(found == (match[1] == "must include"))
    return bool(results), all(results)


class Evaluator:
    def __init__(
        self,
        *,
        disabled: frozenset[str] = frozenset(),
        max_characters: int = 20000,
        refusal_escalates: bool = False,
    ) -> None:
        if disabled - set(CHECKS) or not 1 <= max_characters <= 20000:
            raise ValueError("invalid_evaluator_configuration")
        self.disabled = disabled
        self.maximum = max_characters
        self.refusal_escalates = refusal_escalates
        self.failures = 0

    @property
    def version(self) -> str:
        # Runtime toggles are part of identity so disabled checks cannot share keys.
        return (
            EVALUATOR_VERSION
            + ":"
            + ",".join(sorted(self.disabled))
            + f":{self.maximum}:{int(self.refusal_escalates)}"
        )

    def evaluate(
        self,
        request: EvaluationInput,
        response_text: str,
        *,
        finish_reason: str = "stop",
        usage: dict[str, int] | None = None,
    ) -> QualityVerdict:
        started = time.perf_counter_ns()
        try:
            checks = self._checks(request, response_text, finish_reason)
            active = [c for c in checks if c.status != "skipped"]
            failed = [c for c in active if c.status == "fail"]
            verdict: Verdict = (
                "reject"
                if any(c.severity == "hard" for c in failed)
                else ("uncertain" if failed else "accept")
            )
            score = max(0.0, 1 - len(failed) / max(1, len(active)))
        except Exception:
            self.failures += 1
            checks = (CheckResult("evaluator", "skipped", "soft", "internal_error_fail_open"),)
            verdict, score = "accept", 0.0
        return QualityVerdict(
            verdict, score, tuple(checks), self.version, (time.perf_counter_ns() - started) // 1000
        )

    def _checks(
        self,
        request: EvaluationInput,
        response_text: str,
        finish_reason: str,
    ) -> tuple[CheckResult, ...]:
        text = response_text[: self.maximum]
        # Bound before joining: arbitrarily many client messages do not expand work.
        parts, remaining = [], self.maximum
        for message in reversed(request.messages):
            if remaining <= 0:
                break
            parts.append(message[:remaining])
            remaining -= len(parts[-1])
        prompt = "\n".join(reversed(parts))[: self.maximum]
        lower = prompt.lower()
        results: list[CheckResult] = []

        def add(name: str, passed: bool | None, severity: Severity, reason: str) -> None:
            results.append(
                CheckResult(
                    name,
                    "skipped" if passed is None else "pass" if passed else "fail",
                    severity,
                    reason,
                )
            )

        add("empty", bool(text.strip()), "hard", "empty_output" if not text.strip() else "nonempty")
        capped = request.max_tokens is not None and request.max_tokens <= RULES["small_max_tokens"]
        add(
            "truncation",
            None if capped else finish_reason != "length",
            "hard",
            "client_small_cap"
            if capped
            else "finish_length"
            if finish_reason == "length"
            else "complete",
        )
        tokens = re.findall(r"\w+|[^\w\s]", text.lower())
        ratios = []
        if len(tokens) >= 24:
            grams = [tuple(tokens[i : i + 3]) for i in range(len(tokens) - 2)]
            ratios.append(1 - len(set(grams)) / len(grams))
            ratios.append(max(Counter(tokens).values()) / len(tokens))
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if len(lines) >= 5:
            ratios.append(1 - len(set(lines)) / len(lines))
        repetition = max(ratios, default=0)
        add(
            "degeneration",
            repetition < RULES["repeat_soft"],
            "hard" if repetition >= RULES["repeat_hard"] else "soft",
            "repetition" if repetition >= RULES["repeat_soft"] else "normal",
        )

        def script(value: str) -> str:
            counts = Counter(
                "latin"
                if "a" <= c.lower() <= "z"
                else "cyrillic"
                if "\u0400" <= c <= "\u04ff"
                else "cjk"
                if "\u4e00" <= c <= "\u9fff"
                else "devanagari"
                if "\u0900" <= c <= "\u097f"
                else "other"
                for c in value
                if c.isalpha()
            )
            if not counts or sum(counts.values()) < 12:
                return "unknown"
            key, count = counts.most_common(1)[0]
            return key if count / sum(counts.values()) > 0.8 else "unknown"

        source, target = script(prompt), script(text)
        language_request = bool(
            re.search(r"\b(?:translate|translation|respond in|answer in)\b", lower)
        )
        add(
            "language",
            None if language_request or "unknown" in (source, target) else source == target,
            "soft",
            "script_heuristic",
        )
        refusal = any(phrase in text.lower() for phrase in RULES["refusals"])
        add(
            "refusal",
            not refusal if self.refusal_escalates else None,
            "soft",
            "refusal_detected" if refusal else "no_refusal",
        )
        fmt = request.response_format or {}
        json_required = fmt.get("type") in ("json_object", "json_schema") or bool(
            re.search(
                r"\b(?:return|output|respond (?:only )?with|answer (?:only )?with) "
                r"(?:only |valid |a )?json\b",
                lower,
            )
        )
        if json_required:
            if len(response_text) > self.maximum:
                add("structured", None, "hard", "output_exceeds_scan_bound")
            else:
                try:
                    parsed = parse_json(strip_fence(text))
                    schema = fmt.get("json_schema", {}).get("schema")
                    if schema is not None:
                        if not safe_schema(schema):
                            add("structured", None, "hard", "unsupported_schema")
                        else:
                            Draft202012Validator.check_schema(schema)
                            valid = (
                                next(Draft202012Validator(schema).iter_errors(parsed), None) is None
                            )
                            add(
                                "structured",
                                valid,
                                "hard",
                                "schema_valid" if valid else "schema_invalid",
                            )
                    else:
                        add("structured", True, "hard", "json_valid")
                except (ValueError, RecursionError):
                    add("structured", False, "hard", "json_invalid")
        else:
            add("structured", None, "hard", "not_requested")
        applicable, passed = constraints(prompt, text)
        add(
            "constraints",
            passed if applicable else None,
            "hard",
            "explicit_constraint" if applicable else "not_confident",
        )
        task_results: list[bool] = []
        options = re.findall(r"(?m)^\s*([A-H])[.)]\s+\S", prompt)
        if len(options) >= 2:
            answer = re.fullmatch(r"\s*(?:Answer:\s*)?([A-H])[.)]?\s*", text, re.I)
            task_results.append(bool(answer and answer[1].upper() in options))
        labels = re.search(
            r"\bclassify .{0,200}?\b(?:labels|categories): ([\w -]+(?:, [\w -]+)+)\.?$", lower
        )
        if labels:
            task_results.append(text.strip().lower() in [v.strip() for v in labels[1].split(",")])
        code_requested = bool(
            re.search(
                r"\b(?:write|generate|provide) (?:a |some )?(?:python |javascript )?code\b", lower
            )
        )
        blocks = re.findall(r"```([\w]*)\s*\n(.*?)\n```", text, re.DOTALL)
        if code_requested:
            task_results.append(bool(blocks))
        for language, code in blocks[:20]:
            try:
                if language.lower() in ("py", "python"):
                    ast.parse(code)  # Syntax only. Never compile, eval or execute.
                    task_results.append(True)
                elif language.lower() == "json":
                    parse_json(code)
                    task_results.append(True)
            except (ValueError, SyntaxError, RecursionError):
                task_results.append(False)
        expression = extract_expression(prompt)
        if expression is not None:
            numbers = re.findall(r"(?<![\w.])[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", text)
            task_results.append(bool(numbers))
            try:
                expected = compute(expression)
                # Multiple numbers are ambiguous (steps, units); no guess is made.
                correct = (
                    math.isclose(float(numbers[0]), expected, rel_tol=1e-6, abs_tol=1e-8)
                    if len(numbers) == 1
                    else None
                )
                add(
                    "arithmetic",
                    correct,
                    "hard",
                    "numeric_match"
                    if correct
                    else "ambiguous_answer"
                    if correct is None
                    else "numeric_mismatch",
                )
            except (ValueError, SyntaxError, ArithmeticError, RecursionError):
                add("arithmetic", None, "hard", "unsupported_expression")
        else:
            add("arithmetic", None, "hard", "not_confident")
        add(
            "task",
            all(task_results) if task_results else None,
            "hard",
            "task_format" if task_results else "not_confident",
        )
        words = len(text.split())
        detail = any(phrase in lower for phrase in RULES["detail_words"])
        brief = bool(re.search(r"\b(?:briefly|one word|short answer)\b", lower))
        add(
            "plausibility",
            words >= RULES["short_detail_words"]
            if detail
            else words <= RULES["long_brief_words"]
            if brief
            else None,
            "soft",
            "length_heuristic",
        )
        return tuple(
            CheckResult(c.name, "skipped", c.severity, "disabled") if c.name in self.disabled else c
            for c in results
        )
