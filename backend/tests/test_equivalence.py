from fractions import Fraction

import pytest

from app.services.equivalence import (
    Equivalence,
    arithmetic_answer_matches,
    canonical,
    equivalence_key,
)


@pytest.mark.parametrize(
    "prompt", ["2+3", "What is 2 + 3?", "Calculate 2+3", "what is the ans of  2+3", "Evaluate 2+3."]
)
def test_arithmetic_normalization(prompt: str) -> None:
    assert canonical(prompt) == Equivalence("arithmetic", "2+3")
    assert equivalence_key(prompt) == equivalence_key("2+3")


@pytest.mark.parametrize(
    "prompt",
    [
        "2+4",
        "2-3",
        "3+2",
        "02+3",
        "2*3",
        "2/3",
        "2 + 3 kg",
        "do not calculate 2+3",
        "calculate 2+3 in JSON",
        "2 3+3",
        "2+3 and explain",
        "2+3 = 5",
        "2+3; print(5)",
        "2+3+4",
        "What is 2+3 in base 8?",
        "2+3%",
        "What is my balance?",
    ],
)
def test_arithmetic_non_equivalence(prompt: str) -> None:
    assert canonical(prompt) != canonical("2+3")


def test_restricted_definition_and_operators() -> None:
    assert canonical("What does a bloom filter mean?") == canonical("Define a bloom filter.")
    assert canonical("Define a bloom filter") != canonical("Define a Bloom filter")
    assert canonical("What is a bloom filter in Java?") is None
    assert canonical("What is the definition of a mutex?") == canonical("Define a mutex")
    assert canonical("What is a very complicated seven word phrase here?") is None
    assert canonical("x" * 129) is None
    assert canonical("5/0") is None
    assert canonical("6\u00d77") == canonical("6*7")
    assert canonical("6\u00f72") == canonical("6/2")
    assert equivalence_key(None) is None


@pytest.mark.parametrize(
    "answer,expected",
    [
        ("5", True),
        ("2 + 3 = 5", True),
        ("The answer is **5**.", True),
        ("5.0", True),
        ("4", False),
        ("2+2=5", False),
        ("5 kg", False),
        ("5 or 6", False),
        ("5/0", False),
        ("5" * 129, False),
    ],
)
def test_arithmetic_answer_verification(answer: str, expected: bool) -> None:
    proof = canonical("2+3")
    assert proof is not None
    assert arithmetic_answer_matches(proof, answer) is expected


def test_fractional_answer_and_wrong_proof() -> None:
    proof = canonical("1/2")
    assert proof is not None
    assert arithmetic_answer_matches(proof, str(Fraction(1, 2)))
    assert not arithmetic_answer_matches(Equivalence("definition", "mutex"), "5")
