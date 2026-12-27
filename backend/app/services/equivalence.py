"""Narrow, deterministic equivalence for standalone arithmetic and definitions."""

import hashlib
import operator
import re
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

ARITHMETIC = re.compile(
    r"(?:what is |what is the (?:ans|answer) (?:of|to) |calculate |evaluate )?"
    r"([0-9]{1,12})\s*([+*/\-\u00d7\u00f7])\s*([0-9]{1,12})[?.]?",
    re.I,
)
DEFINITION = re.compile(
    r"(?:what is the definition of |what is |define )([A-Za-z][A-Za-z -]{1,80}?)[?.]?",
    re.I,
)
MEANING = re.compile(r"what does ([A-Za-z][A-Za-z -]{1,80}?) mean[?.]?", re.I)
DIRECTIVES = re.compile(
    r"\b(my|our|your|today|current|latest|not|without|with|using|in|for|as|and|or|of|"
    r"how|why|when|where|write|explain|answer|format|example|compare|summarize|"
    r"briefly|succinctly|detailed|bullets?|json|markdown|code|only|exact)\b",
    re.I,
)
OPERATORS: dict[str, Callable[[Fraction, Fraction], Fraction]] = {
    "+": operator.add,
    "-": operator.sub,
    "*": operator.mul,
    "/": operator.truediv,
}


@dataclass(frozen=True)
class Equivalence:
    kind: str
    text: str

    @property
    def key(self) -> str:
        return hashlib.sha256(f"equivalence-v1:{self.kind}:{self.text}".encode()).hexdigest()


def canonical(text: str) -> Equivalence | None:
    """Match a closed grammar; preserve operands, order, operators and subject case."""
    text = " ".join(text.split())
    if len(text) > 128:
        return None
    math = ARITHMETIC.fullmatch(text)
    if math is not None:
        symbol = math[2].replace("\u00d7", "*").replace("\u00f7", "/")
        if symbol == "/" and int(math[3]) == 0:
            return None
        return Equivalence("arithmetic", f"{math[1]}{symbol}{math[3]}")
    match = DEFINITION.fullmatch(text) or MEANING.fullmatch(text)
    if match is None:
        return None
    subject = " ".join(match[1].split())
    if DIRECTIVES.search(subject) or len(subject.split()) > 6:
        return None
    return Equivalence("definition", subject)


def equivalence_key(text: str | None) -> str | None:
    match = canonical(text) if text is not None else None
    return match.key if match else None


def arithmetic_answer_matches(match: Equivalence, answer: str) -> bool:
    """Verify a plain numeric answer or the same equation, without eval or code execution."""
    expression = ARITHMETIC.fullmatch(match.text)
    if expression is None:
        return False
    left, symbol, right = expression.groups()
    expected = OPERATORS[symbol](Fraction(int(left)), Fraction(int(right)))
    answer = answer.strip()
    if len(answer) > 128:
        return False
    answer = re.sub(r"^(?:the answer is |answer:\s*)", "", answer, flags=re.I).rstrip(".").strip()
    if "=" in answer:
        equation, answer = answer.split("=", 1)
        if canonical(equation) != match:
            return False
    answer = answer.strip().removeprefix("**").removesuffix("**").strip()
    if not re.fullmatch(r"-?[0-9]{1,24}(?:\.[0-9]{1,24}|/[0-9]{1,24})?", answer):
        return False
    try:
        return Fraction(answer) == expected
    except ZeroDivisionError:
        return False
