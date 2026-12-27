import time
from pathlib import Path

import pytest

from app.services.match_guards import GuardPipeline, definition_pair, supported_language

ACCEPT: dict[str, list[tuple[str, str]]] = {
    "numeric": [
        ("5 second", "5 seconds"),
        ("one day", "1 day"),
        ("two dollars", "2 dollars"),
        ("third item", "3rd item"),
        ("five kg", "5 kilograms"),
        ("ten hours", "10 hours"),
        ("0.5 m", "0.5 meters"),
        ("20%", "20%"),
        ("$10", "$10"),
        ("1-5", "1-5"),
        ("v1.2", "v1.2"),
        ("09:00", "09:00"),
        ("2025-01-01", "2025-01-01"),
        ("Monday", "Monday"),
        ("no quantity", "a description"),
        ("10 then 20", "20 then 10"),
    ],
    "entity": [
        ("Explain Python", "Describe Python"),
        ("Alice and Bob", "Bob and Alice"),
        ("Use HTTP", "Describe HTTP"),
        ('Use "red"', 'Describe "red"'),
        ("Use user_id", "Describe user_id"),
        ("Use getUser", "Describe getUser"),
        ("Use /api/v1", "Describe /api/v1"),
        ("Use a@b.com", "Describe a@b.com"),
        ("Use https://a.io", "Describe https://a.io"),
        ("Use Redis", "Describe Redis"),
        ("Explain CPU", "Describe CPU"),
        ("Is Alice ready?", "Was Alice ready?"),
        ("foo", "bar"),
        ("Use API twice API", "Describe API API"),
        ("Copy C:\\tmp\\a.py", "Describe C:\\tmp\\a.py"),
    ],
    "order": [
        ("Alice vs Bob", "Alice versus Bob"),
        ("from A to B", "from A to B"),
        ("Alice paid Bob", "Alice paid Bob"),
        ("Alpha before Beta", "Alpha before Beta"),
        ("Alpha after Beta", "Alpha after Beta"),
        ("A over B", "A over B"),
        ("A into B", "A into B"),
        ("A between B and C", "A between B and C"),
        ("A than B", "A than B"),
        ("A then B", "A then B"),
        ("A gave B", "A gave B"),
        ("A sent B", "A sent B"),
        ("A and B", "B and A"),
        ("no entities", "no entities"),
        ("Explain JSON to YAML", "Describe JSON to YAML"),
    ],
    "polarity": [
        ("not delete file", "not delete file"),
        ("never run task", "never run task"),
        ("no access", "no access"),
        ("without logging", "without logging"),
        ("cannot run", "cannot run"),
        ("can't run", "can't run"),
        ("unless ready", "unless ready"),
        ("except Alice", "except Alice"),
        ("neither red nor blue", "neither red nor blue"),
        ("not never run", "not never run"),
        ("enable logs", "enable logs"),
        ("increase capacity", "increase capacity"),
        ("safe access", "safe access"),
        ("Buy shares", "Buy shares"),
        ("a description", "another description"),
    ],
    "qualifier": [
        ("adult", "adults"),
        ("child", "children"),
        ("pregnant", "pregnancy"),
        ("beginner", "novice"),
        ("experts", "advanced"),
        ("infant", "infants"),
        ("senior", "seniors"),
        ("free", "free"),
        ("paid", "paid"),
        ("personal", "personal"),
        ("business", "business"),
        ("men", "men"),
        ("women", "women"),
        ("public", "public"),
        ("global", "global"),
    ],
    "task": [
        ("What causes rain?", "Why does rain happen?"),
        ("explain", "describe"),
        ("define", "explain"),
        ("implement", "write"),
        ("create", "build"),
        ("fix", "debug"),
        ("repair", "fix"),
        ("summarize", "summary"),
        ("translate", "translate"),
        ("compare", "compare"),
        ("list", "list"),
        ("convert", "convert"),
        ("why fail", "why crash"),
        ("where stored", "where located"),
        ("who runs", "who owns"),
        ("when ready", "when finished"),
    ],
    "code": [
        ("`x + 1`", "`x+1`"),
        ("`a[0]`", "`a [ 0 ]`"),
        ("`return x`", "`return   x`"),
        ("`f(a,b)`", "`f( a, b )`"),
        ("`a == b`", "`a==b`"),
        ("`x.y()`", "`x . y ( )`"),
        ("`{'a':1}`", "`{ 'a' : 1 }`"),
        ("`a+b*c`", "`a + b * c`"),
        ("`x += 1`", "`x+=1`"),
        ("`a and b`", "`a  and  b`"),
        ("`await f()`", "`await  f ( )`"),
        ("`x in a`", "`x  in  a`"),
        ("`a != b`", "`a!=b`"),
        ("no code", "also no code"),
        ('`"a b"`', '`"a b"`'),
    ],
    "overlap": [
        (f"Explain {topic} in detail", f"Describe {topic} briefly")
        for topic in (
            "password reset",
            "billing invoice",
            "account recovery",
            "order tracking",
            "binary search",
            "merge sort",
            "connection pooling",
            "revenue forecast",
            "risk analysis",
            "solar energy",
            "river erosion",
            "cloud formation",
            "seed growth",
            "ocean currents",
            "data validation",
        )
    ],
}
REJECT: dict[str, list[tuple[str, str]]] = {
    "numeric": [
        ("one", "two"),
        ("10", "100"),
        ("0.5", "0.6"),
        ("20%", "30%"),
        ("$10", "$20"),
        ("v1.2", "v2.1"),
        ("09:00", "10:00"),
        ("2025-01-01", "2025-01-02"),
        ("1-5", "1-6"),
        ("first", "second"),
        ("10 kg", "10 g"),
        ("5 seconds", "5 minutes"),
        ("meters", "feet"),
        ("Monday", "Tuesday"),
        ("10 10", "10"),
    ],
    "entity": [
        ("Alice", "Bob"),
        ("HTTP", "HTTPS"),
        ("Python", "Java"),
        ("user_id", "User_id"),
        ("getUser", "getuser"),
        ('"red"', '"blue"'),
        ("/api/v1", "/api/v2"),
        ("a@b.com", "c@b.com"),
        ("https://a.io", "https://b.io"),
        ("Redis", "PostgreSQL"),
        ("API API", "API"),
        ("C:\\a.py", "C:\\b.py"),
        ("India", "Canada"),
        ("Alice Bob", "Alice"),
        ("CPU", "GPU"),
    ],
    "order": [
        (f"{a} {cue} {b}", f"{b} {cue} {a}")
        for a, b, cue in [
            ("Alice", "Bob", "vs"),
            ("A", "B", "versus"),
            ("A", "B", "than"),
            ("A", "B", "before"),
            ("A", "B", "after"),
            ("A", "B", "over"),
            ("A", "B", "into"),
            ("A", "B", "between"),
            ("A", "B", "then"),
            ("Alice", "Bob", "paid"),
            ("Alice", "Bob", "gave"),
            ("Alice", "Bob", "sent"),
            ("JSON", "YAML", "to"),
            ("East", "West", "from"),
            ("English", "Spanish", "to"),
        ]
    ],
    "polarity": [
        ("not run", "run"),
        ("never run", "run"),
        ("no access", "access"),
        ("without logging", "with logging"),
        ("cannot run", "can run"),
        ("can't run", "can run"),
        ("unless ready", "ready"),
        ("except Alice", "Alice"),
        ("neither red nor blue", "red and blue"),
        ("not never run", "not run"),
        ("enable", "disable"),
        ("increase", "decrease"),
        ("safe", "unsafe"),
        ("buy", "sell"),
        ("not delete but keep", "delete but not keep"),
    ],
    "qualifier": [
        ("adult", "child"),
        ("infant", "senior"),
        ("pregnant", "adult"),
        ("beginner", "expert"),
        ("free", "paid"),
        ("personal", "business"),
        ("men", "women"),
        ("public", "private"),
        ("local", "global"),
        ("all", "some"),
        ("free", ""),
        ("beginner", ""),
        ("infant", "adult"),
        ("senior", "child"),
        ("business", ""),
    ],
    "task": [
        ("explain", "implement"),
        ("describe", "debug"),
        ("summarize", "translate"),
        ("list", "compare"),
        ("write", "fix"),
        ("convert", "explain"),
        ("implement", "debug"),
        ("compare", "summary"),
        ("translate", "list"),
        ("fix", "describe"),
        ("why fail", "when fail"),
        ("where", "who"),
        ("how much", "how reliable"),
        ("what", "who"),
        ("when", "where"),
    ],
    "code": [
        ("`x+1`", "`x-1`"),
        ("`a[0]`", "`a[1]`"),
        ("`return x`", "`return not x`"),
        ("`f(a,b)`", "`f(b,a)`"),
        ("`a==b`", "`a!=b`"),
        ("`x.sort()`", "`x.reverse()`"),
        ("`a and b`", "`a or b`"),
        ("`await f()`", "`f()`"),
        ("`x in a`", "`x not in a`"),
        ("`x`", "x"),
        ('`"a b"`', '`"ab"`'),
        ("`Foo`", "`foo`"),
        ("```x+1```", "```x-1```"),
        ("return x", "return y"),
        ("x = 1", "x = 2"),
    ],
    "overlap": [
        (f"Explain {topic}", "Volcanoes erupt violently")
        for topic in (
            "password reset",
            "billing invoice",
            "account recovery",
            "order tracking",
            "binary search",
            "merge sort",
            "connection pooling",
            "revenue forecast",
            "risk analysis",
            "solar energy",
            "river erosion",
            "cloud formation",
            "seed growth",
            "ocean currents",
            "data validation",
        )
    ],
}


@pytest.mark.parametrize(
    ("name", "left", "right", "expected"),
    [
        (name, a, b, expected)
        for expected, cases in [(True, ACCEPT), (False, REJECT)]
        for name, pairs in cases.items()
        for a, b in pairs
    ],
)
def test_guard_tables(name: str, left: str, right: str, expected: bool) -> None:
    assert GuardPipeline().check(name, left, right) is expected


def test_pipeline_order_toggles_and_timing() -> None:
    guard = GuardPipeline()
    assert guard.evaluate("Give Alice 10 dollars", "Give Bob 20 dollars") == "guard_numeric"
    assert (
        GuardPipeline(disabled=("numeric",)).evaluate(
            "Give Alice 10 dollars", "Give Bob 20 dollars"
        )
        == "guard_entity"
    )
    assert GuardPipeline(disabled=GuardPipeline.names).evaluate("a", "b") is None
    assert guard.evaluate("Explain password reset", "Describe password reset") is None
    with pytest.raises(ValueError, match="Unknown"):
        guard.check("missing", "a", "b")
    began = time.perf_counter()
    for _ in range(1000):
        guard.evaluate("Explain password reset", "Describe password reset")
    assert (time.perf_counter() - began) / 1000 < 0.001


def test_language_and_lexicon_loading(tmp_path: Path) -> None:
    assert supported_language("Explain this English sentence")
    assert supported_language("caf\u00e9")
    assert supported_language("123")
    assert not supported_language("\u4f60\u597d\u4e16\u754c")
    assert not supported_language("\u0928\u092e\u0938\u094d\u0924\u0947")
    assert supported_language("kaise karte hain")  # Documented romanized-text limitation.
    with pytest.raises(FileNotFoundError):
        GuardPipeline(lexicon_path=tmp_path / "missing.json")


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("twenty five dollars", "25 dollars"),
        ("one hundred and five days", "105 days"),
        ("two thousand three", "2003"),
        ("twenty-second", "22nd"),
        ("one second", "1 seconds"),
        ("$10", "10 dollars"),
        ("20%", "20 percent"),
        ("0.50", "0.5"),
    ],
)
def test_numeric_normalization(left: str, right: str) -> None:
    assert GuardPipeline().check("numeric", left, right)


def test_phase6_smoke_near_misses_are_rejected() -> None:
    from scripts.benchmark_cache_quality import NEAR_MISSES

    guard = GuardPipeline()
    for left, right in NEAR_MISSES:
        assert guard.evaluate(left, right) is not None, (left, right)


def test_guard_profiles_and_invalid_toggles() -> None:
    assert GuardPipeline(profile="numeric_only").evaluate("Alice", "Bob") is None
    with pytest.raises(ValueError, match="Unknown disabled"):
        GuardPipeline(disabled=("missing",))


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("version v1.2", "version v2.1"),
        ("Use variable x", "Use variable y"),
        ("Call function parse", "Call function render"),
        ("Use parameter UserID", "Use parameter userID"),
    ],
)
def test_entity_identifier_cues(left: str, right: str) -> None:
    assert not GuardPipeline().check("entity", left, right)


def test_large_number_words_and_unlisted_units() -> None:
    guard = GuardPipeline()
    assert guard.check("numeric", "two million widgets", "2000000 widgets")
    assert not guard.check("numeric", "one million widgets", "one widget")
    assert not guard.check("numeric", "5 widgets", "5 gadgets")
    assert not guard.check("numeric", "-5 dollars", "5 dollars")


@pytest.mark.parametrize(
    "left,right,expected",
    [
        ("What is a red-black tree?", "What does a red-black tree mean?", True),
        ("What is a red-black tree?", "Define a red-black tree.", True),
        ("What is a red-black tree?", "What is the height of a red-black tree?", False),
        ("What is HTTP 401?", "What is HTTP 403?", False),
        ("What is 3+4?", "What is 3+5?", False),
        ("What is Paris?", "What is Prague?", False),
        ("What is my account balance?", "What does my account balance mean?", False),
        ("What is a mutex?", "What is not a mutex?", False),
        ("What is a mutex?", "Explain a mutex in JSON", False),
        ("What is Python?", "What is Java?", False),
        ("What is the date today?", "What does the date today mean?", False),
    ],
)
def test_byok_definition_scope(left: str, right: str, expected: bool) -> None:
    assert definition_pair(left, right) is expected
