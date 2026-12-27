"""Cheap, conservative English pair checks backed by versioned lexicons."""

import json
import re
import unicodedata
from collections import Counter
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

LEXICON_PATH = Path(__file__).with_name("data") / "match_guards_v1.json"
WORDS = re.compile(r"[A-Za-z]+(?:n't)?|\d+|[^\s\w]", re.IGNORECASE)
NUMBER = re.compile(r"(?<!\w)[+-]?(?:v?\d+(?:[.:/-]\d+)*(?:st|nd|rd|th)?%?)\b%?", re.I)
IDENTIFIER = re.compile(
    r"\b[vV]\d+(?:\.\d+)+\b|https?://[^\s]+|[\w.+-]+@[\w.-]+\.[A-Za-z]+|"
    r"(?:[A-Za-z]:)?[/\\][\w./\\-]+|\b\w+_\w+\b|"
    r"\b[a-z]+[A-Z]\w*\b|\b[A-Z][A-Za-z0-9]*\b|"
    r'"[^"\n]+"|\'[^\'\n]+\''
)
CODE = re.compile(
    r"```[\s\S]*?```|`[^`\n]+`|^(?:\s*(?:def |class |return |if |for |\w+\s*=).*)$", re.M
)


class GuardPipeline:
    names = ("numeric", "entity", "order", "polarity", "qualifier", "task", "code", "overlap")

    def __init__(
        self,
        *,
        disabled: tuple[str, ...] = (),
        overlap: float = 0.15,
        profile: str = "strict",
        lexicon_path: Path = LEXICON_PATH,
    ) -> None:
        self.lexicon: dict[str, Any] = json.loads(lexicon_path.read_text(encoding="utf-8"))
        self.version = str(self.lexicon["version"])
        self.disabled = tuple(set(disabled) | set(self.lexicon["profiles"][profile]))
        if set(self.disabled) - set(self.names):
            raise ValueError("Unknown disabled guard")
        self.minimum_overlap = overlap
        self.named_identifier = re.compile(
            r"\b(?:"
            + "|".join(re.escape(cue) for cue in self.lexicon["identifier_cues"])
            + r")\s+([A-Za-z_]\w*)",
            re.I,
        )
        number_words = "|".join((*self.lexicon["numbers"], *self.lexicon["scales"]))
        self.number_phrase = re.compile(
            rf"\b(?:{number_words})(?:[ -]+(?:and[ -]+)?(?:{number_words}))*\b",
            re.I,
        )

    def number_phrase_value(self, match: re.Match[str]) -> str:
        if match[0].lower() == "second" and re.search(r"\d\s*$", match.string[: match.start()]):
            return "seconds"
        words = match[0].lower().replace("-", " ").split()
        suffix = ""
        if len(words) > 1 and words[-1] == "second" and "-second" not in match[0]:
            words.pop()
            suffix = " seconds"
        total = partial = 0
        for word in words:
            scale = self.lexicon["scales"].get(word)
            if scale == 100:
                partial = max(1, partial) * scale
            elif scale is not None:
                total += max(1, partial) * scale
                partial = 0
            elif word != "and":
                partial += self.lexicon["numbers"][word]
        return str(total + partial) + suffix

    def tokens(self, text: str) -> list[str]:
        return re.findall(r"[a-z]+(?:'[a-z]+)?", text.lower())

    def content(self, text: str) -> set[str]:
        return set(self.tokens(text)) - set(self.lexicon["stopwords"])

    def numeric(self, text: str) -> Counter[str]:
        units = self.lexicon["units"]
        text = re.sub(
            r"([$€£])\s*(\d+(?:\.\d+)?)",
            lambda m: m[2] + " " + self.lexicon["currency"][m[1]],
            text,
        )
        text = text.replace("%", " percent")
        text = self.number_phrase.sub(self.number_phrase_value, text)
        found: Counter[str] = Counter()
        for match in NUMBER.finditer(text):
            raw = match[0].lower().replace(" ", "")
            raw = re.sub(r"(?<=\d)(st|nd|rd|th)$", "", raw)
            try:
                raw = str(Decimal(raw).normalize())
            except InvalidOperation:
                pass
            after = re.match(r"\s*([A-Za-z]+)", text[match.end() :])
            unit = units.get(after[1].lower(), "") if after else ""
            if after and not unit:
                token = after[1].lower()
                grammar = set(
                    self.lexicon["stopwords"] + self.lexicon["order"] + self.lexicon["negation"]
                )
                if token not in grammar:
                    unit = "word:" + token
            found[raw + (":" + unit if unit else "")] += 1
        # Units and named dates also matter without explicit numeric quantities.
        for token in self.tokens(text):
            if token in units:
                found["unit:" + units[token]] += 1
            if token in self.lexicon["calendar"]:
                found["calendar:" + token] += 1
        return found

    def entities(self, text: str) -> list[str]:
        ignored = set(self.lexicon["initial_words"])
        terms = {
            (m.start(), m[0].rstrip(".,?!"))
            for m in IDENTIFIER.finditer(text)
            if m[0].lower() not in ignored or m[0] == "A"
        }
        terms.update((m.start(1), m[1]) for m in self.named_identifier.finditer(text))
        terms.update(
            (m.start(), m[0])
            for m in re.finditer(r"\b[A-Za-z]+\b", text)
            if m[0].lower() in self.lexicon["entity_tokens"]
        )
        return [term for _, term in sorted(terms)]

    def polarity(self, text: str) -> tuple[list[tuple[str, ...]], Counter[str]]:
        tokens = self.tokens(text)
        cues = set(self.lexicon["negation"])
        stops = set(self.lexicon["stopwords"])
        scopes = [
            tuple(t for t in tokens[i + 1 : i + 5] if t not in stops)
            for i, token in enumerate(tokens)
            if token in cues or token.endswith("n't")
        ]
        return scopes, Counter(t for t in tokens if t in self.lexicon["antonyms"])

    def qualifiers(self, text: str) -> set[str]:
        mapping = self.lexicon["qualifiers"]
        return {mapping[token] for token in self.tokens(text) if token in mapping}

    def tasks(self, text: str) -> set[str]:
        mapping = self.lexicon["intents"]
        result = {mapping[t] for t in self.tokens(text) if t in mapping}
        question = re.match(r"\s*(why|when|where|who|how much|how many)\b", text.lower())
        if question:
            result.add("question:" + question[1])
        if text.lower().startswith("what causes"):
            result.add("question:why")
        return result or {"explain"}

    def code(self, text: str) -> list[list[str]]:
        return [
            re.findall(r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\w+|[^\w\s]""", span)
            for span in CODE.findall(text)
        ]

    def check(self, name: str, left: str, right: str) -> bool:
        if name == "numeric":
            return self.numeric(left) == self.numeric(right)
        if name == "entity":
            return Counter(self.entities(left)) == Counter(self.entities(right))
        if name == "order":
            cues = set(self.lexicon["order"])
            return not cues.intersection(self.tokens(left) + self.tokens(right)) or (
                self.entities(left) == self.entities(right)
            )
        if name == "polarity":
            return self.polarity(left) == self.polarity(right)
        if name == "qualifier":
            return self.qualifiers(left) == self.qualifiers(right)
        if name == "task":
            return self.tasks(left) == self.tasks(right)
        if name == "code":
            return self.code(left) == self.code(right)
        if name == "overlap":
            a, b = self.content(left), self.content(right)
            return len(a & b) / max(1, len(a | b)) >= self.minimum_overlap
        raise ValueError(f"Unknown guard: {name}")

    def evaluate(self, left: str, right: str) -> str | None:
        for name in self.names:
            if name not in self.disabled and not self.check(name, left, right):
                return "guard_" + name
        return None


def supported_language(text: str) -> bool:
    letters = [character for character in text if character.isalpha()]
    latin = sum("LATIN" in unicodedata.name(character, "") for character in letters)
    return not letters or latin / len(letters) >= 0.9


def definition_pair(left: str, right: str) -> bool:
    """Conservative experimental gate for standalone definitions of the same subject."""

    def subject(text: str) -> str | None:
        match = re.fullmatch(
            r"(?:what is |define )([a-zA-Z][a-zA-Z0-9 -]{1,80}?)[?.]?",
            text.strip(),
            re.I,
        )
        if match is None:
            match = re.fullmatch(
                r"what does ([a-zA-Z][a-zA-Z0-9 -]{1,80}?) mean[?.]?", text.strip(), re.I
            )
        if match is None:
            return None
        value = match[1].lower().strip()
        if re.search(r"\b(my|our|your|today|current|latest|not|without)\b", value):
            return None
        return value

    first = subject(left)
    return first is not None and first == subject(right)
