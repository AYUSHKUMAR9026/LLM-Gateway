"""Runtime checks see request text, never offline answers or verifier specifications."""

import ast
from dataclasses import fields
from pathlib import Path

import pytest

from app.quality.arithmetic import compute, extract_expression
from app.quality.evaluator import (
    CHECKS,
    EvaluationInput,
    Evaluator,
    parse_json,
    safe_schema,
    strip_fence,
)


def check(name: str, prompt: str, answer: str, **kwargs: object) -> tuple[str, str]:
    result = Evaluator().evaluate(EvaluationInput((prompt,)), answer, **kwargs)  # type: ignore[arg-type]
    item = next(c for c in result.checks if c.name == name)
    return item.status, item.severity


@pytest.mark.parametrize("index", range(20))
def test_empty(index: int) -> None:
    text = (" \n\t" * index) if index < 10 else str(index)
    assert check("empty", "Hello", text)[0] == ("fail" if index < 10 else "pass")


@pytest.mark.parametrize("cap", [None, *range(1, 19), 129, 1024])
def test_truncation(cap: int | None) -> None:
    verdict = Evaluator().evaluate(
        EvaluationInput(("Hello",), cap), "Hello", finish_reason="length"
    )
    assert verdict.verdict == ("accept" if cap is not None and cap <= 128 else "reject")


@pytest.mark.parametrize("index", range(20))
def test_degeneration(index: int) -> None:
    text = (
        "loop " * (100 + index) if index < 10 else " ".join(f"word{n}" for n in range(100 + index))
    )
    assert check("degeneration", "Hello", text)[0] == ("fail" if index < 10 else "pass")


@pytest.mark.parametrize("index", range(20))
def test_language(index: int) -> None:
    prompt = "Explain the history of this place. " + str(index)
    answer = "Это довольно длинное объяснение истории города."
    if index < 10:
        assert check("language", prompt, answer)[0] == "fail"
    else:
        assert check("language", "Translate: " + prompt, answer)[0] == "skipped"


@pytest.mark.parametrize("index", range(20))
def test_refusal(index: int) -> None:
    answer = "I cannot assist with this request. " + str(index)
    verdict = Evaluator().evaluate(EvaluationInput(("Hello",)), answer)
    assert verdict.verdict == "accept"
    refusal = next(c for c in verdict.checks if c.name == "refusal")
    assert refusal.reason == "refusal_detected" and refusal.status == "skipped"
    assert (
        Evaluator(refusal_escalates=True).evaluate(EvaluationInput(("Hello",)), answer).verdict
        == "uncertain"
    )


@pytest.mark.parametrize("index", range(20))
def test_structured(index: int) -> None:
    answer = '{"x":' + str(index) + ("}" if index < 10 else "")
    assert check("structured", "Return JSON", answer)[0] == ("pass" if index < 10 else "fail")


@pytest.mark.parametrize("answer", ["[]", "true", "null", "12", '"text"'])
def test_json_object_requires_object(answer: str) -> None:
    request = EvaluationInput(("Hello",), response_format={"type": "json_object"})
    verdict = Evaluator().evaluate(request, answer)
    assert verdict.verdict == "reject"
    assert verdict.failed_checks == ["structured:json_object_required"]


@pytest.mark.parametrize("index", range(20))
def test_constraints(index: int) -> None:
    count = index + 1
    text = "\n".join(f"- item {n}" for n in range(count))
    assert check("constraints", f"Give exactly {count} bullet points", text)[0] == "pass"
    assert check("constraints", f"Give exactly {count + 1} items", text)[0] == "fail"


@pytest.mark.parametrize("index", range(20))
def test_task(index: int) -> None:
    text = f"```python\nx = {index}\n```" if index < 10 else "```python\nx = (\n```"
    assert check("task", "Write Python code", text)[0] == ("pass" if index < 10 else "fail")


@pytest.mark.parametrize("index", range(20))
def test_arithmetic(index: int) -> None:
    assert check("arithmetic", f"What is {index}+3?", str(index + 3))[0] == "pass"
    assert check("arithmetic", f"Calculate {index}+3", str(index + 4))[0] == "fail"
    assert (
        check("arithmetic", f"Calculate {index}+3", "There are 2 possible answers: 3 and 4")[0]
        == "skipped"
    )


@pytest.mark.parametrize("index", range(20))
def test_plausibility(index: int) -> None:
    answer = " ".join(f"word{n}" for n in range(index + 1))
    assert check("plausibility", "Give a detailed explanation", answer)[0] == (
        "fail" if index < 19 else "pass"
    )


@pytest.mark.parametrize(
    "expression",
    [
        "f()",
        "x+1",
        "2**1000000",
        "1/0",
        "9" * 257,
        "1+" * 100 + "1",
        "1e999",
        "__import__('os')",
        "True",
        "[1]*3",
        "2<<3",
    ],
)
def test_arithmetic_safety(expression: str) -> None:
    with pytest.raises((ValueError, SyntaxError, ArithmeticError)):
        compute(expression)


def test_boundary() -> None:
    assert {f.name for f in fields(EvaluationInput)} == {
        "messages",
        "max_tokens",
        "response_format",
    }
    package = Path("app/quality")
    forbidden = {"eval", "verifiers", "routing_dataset", "expected", "verifier"}
    for source in package.rglob("*.py"):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not forbidden.intersection((node.module or "").split("."))
            elif isinstance(node, ast.Import):
                assert all(not forbidden.intersection(n.name.split(".")) for n in node.names)
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in {"eval", "exec", "compile", "__import__"}


def test_fences_schema_and_fail_open(monkeypatch: pytest.MonkeyPatch) -> None:
    assert strip_fence('```json\n{"x":1}\n```') == '{"x":1}'
    fmt = {"type": "json_schema", "json_schema": {"schema": {"type": "object", "required": ["x"]}}}
    evaluator = Evaluator()
    request = EvaluationInput(("Hello",), response_format=fmt)
    assert evaluator.evaluate(request, "{}").verdict == "reject"
    assert evaluator.evaluate(request, '```json\n{"x":1}\n```').verdict == "accept"
    fmt["json_schema"]["schema"] = {"$ref": "https://example.invalid/schema"}  # type: ignore[index]
    assert evaluator.evaluate(request, "{}").checks[5].status == "skipped"
    with pytest.raises(ValueError):
        parse_json("[" * 33 + "0" + "]" * 33)
    with pytest.raises(ValueError):
        parse_json("NaN")
    monkeypatch.setattr(evaluator, "_checks", lambda *args: 1 / 0)
    assert evaluator.evaluate(request, "x").verdict == "accept"
    assert evaluator.failures == 1


def test_other_constraints_and_syntax_only() -> None:
    for prompt, answer, status in [
        ("Answer only yes or no", "yes", "pass"),
        ("Answer only yes or no", "yes indeed", "fail"),
        ("Answer with one of: red, blue", "green", "fail"),
        ('Must include the keyword "red"', "red", "pass"),
        ('Must avoid the word "red"', "red", "fail"),
        ("At most 2 words", "one two three", "fail"),
        ("At most 1 sentences", "One. Two.", "fail"),
        ("Be concise", "Okay", "skipped"),
    ]:
        assert check("constraints", prompt, answer)[0] == status
    assert (
        check("task", "Write Python code", "```python\nraise RuntimeError('never run')\n```")[0]
        == "pass"
    )
    assert check("task", "Choose\nA. red\nB. blue", "C")[0] == "fail"
    assert check("task", "Classify text using labels: red, blue", "red")[0] == "pass"
    assert check("task", "Hello", "```json\nnot JSON\n```")[0] == "fail"
    assert extract_expression("What is the sum of 3 and 4?") == "3+4"
    assert extract_expression("Alice has some apples") is None
    assert compute("-(2+3)*4/2") == -10
    assert check("arithmetic", "Calculate 1000000+1", "1000002")[0] == "fail"
    assert check("task", "Write a Python function", "Missing the code block")[0] == "fail"
    assert check("task", "Choose\nA. red\nB. blue", "A. Red is correct.")[0] == "pass"


def test_toggles_and_bounds() -> None:
    evaluator = Evaluator(disabled=frozenset(CHECKS), max_characters=10)
    assert all(
        c.status == "skipped" for c in evaluator.evaluate(EvaluationInput(("Hi",)), "").checks
    )
    assert evaluator.version != Evaluator().version
    for config in ({"disabled": frozenset({"unknown"})}, {"max_characters": 20001}):
        with pytest.raises(ValueError):
            Evaluator(**config)


def test_disabled_checks_cannot_fail_open_over_enabled_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("disabled syntax/arithmetic check ran")

    monkeypatch.setattr(ast, "parse", forbidden)
    evaluator = Evaluator(disabled=frozenset(set(CHECKS) - {"empty"}))
    request = EvaluationInput(
        ("Calculate 2+3",),
        response_format={"type": "json_schema", "json_schema": {"schema": {"type": "invalid"}}},
    )
    assert evaluator.evaluate(request, " ").verdict == "reject"
    assert evaluator.failures == 0


def test_bounded_skips_and_errors() -> None:
    evaluator = Evaluator(max_characters=11)
    request = EvaluationInput(("ignored", "Return JSON"))
    verdict = evaluator.evaluate(request, "{" + " " * 20 + "}")
    assert (
        next(c for c in verdict.checks if c.name == "structured").reason
        == "output_exceeds_scan_bound"
    )
    assert not safe_schema({"enum": list(range(300))})
    assert Evaluator().evaluate(EvaluationInput(("Calculate 1/0",)), "0").verdict == "accept"
    verdict = Evaluator().evaluate(EvaluationInput(("Return JSON",)), "oops")
    assert verdict.failed_checks == ["structured:json_invalid"]
    with pytest.raises(ValueError):
        compute("9999999999999999")
    profiled = Evaluator(measure_checks=True)
    profiled.evaluate(EvaluationInput(("Calculate 2+3",)), "5")
    assert set(profiled.last_timings_us) == {"prepare", *CHECKS}
    assert all(value >= 0 for value in profiled.last_timings_us.values())
    assert check("structured", "Do not return JSON", "Plain text")[0] == "skipped"
    assert check("structured", 'Explain the phrase "return JSON"', "Plain text")[0] == "skipped"
    assert (
        Evaluator().evaluate(EvaluationInput(("System instructions", "Calculate 2+3")), "6").verdict
        == "reject"
    )
    assert parse_json('{"text": "' + "{" * 40 + '"}') == {"text": "{" * 40}
    assert parse_json('{"text":"a\\"{b"}') == {"text": 'a"{b'}
    assert (
        check("language", "Answer in Spanish", "The book and this text are from the library.")[0]
        == "fail"
    )
    assert (
        check("language", "Answer in Hindi", "This is an English answer with enough letters.")[0]
        == "fail"
    )
