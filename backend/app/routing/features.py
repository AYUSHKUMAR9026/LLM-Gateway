"""One deterministic feature implementation for offline training and runtime."""

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.chat import ChatRequest
from app.services.cost import estimate_usage

Tier = Literal["small", "medium", "powerful"]
Policy = Literal["cost", "balanced", "quality"]
TIERS: tuple[Tier, ...] = ("small", "medium", "powerful")


class RuleConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    router_version: str
    feature_version: str
    policy_version: str
    hashing_dimension: int = Field(gt=0)
    thresholds: dict[Policy, tuple[float, float]]
    ml_thresholds: dict[Policy, float]
    weights: dict[str, float]
    lexicons: dict[str, list[str]]
    long_context_tokens: int
    long_output_tokens: int
    max_feature_characters: int


def load_config(path: Path) -> tuple[RuleConfig, bool]:
    try:
        return RuleConfig.model_validate_json(path.read_text(encoding="utf-8")), True
    except (OSError, ValueError):
        logging.getLogger("gateway").warning("routing_rules_unavailable_using_tenant_default")
        policies: tuple[Policy, ...] = ("cost", "balanced", "quality")
        # These placeholders never score a request: extract() raises so the router
        # takes its existing tenant-default fail-safe with a distinct cache version.
        return RuleConfig(
            router_version="rules-unavailable",
            feature_version="features-unavailable",
            policy_version="routing-policy-unavailable",
            hashing_dimension=2048,
            thresholds={p: (0, 0) for p in policies},
            ml_thresholds={p: 1 for p in policies},
            weights={},
            lexicons={},
            long_context_tokens=4096,
            long_output_tokens=2048,
            max_feature_characters=16000,
        ), False


CONFIG, DATA_AVAILABLE = load_config(Path(__file__).parent / "data" / "rules_v1.json")
WORDS = re.compile(r"\b\w+\b")


@dataclass(frozen=True)
class Features:
    engineered: dict[str, float]
    task: str
    text: str


def extract(chat: ChatRequest) -> Features:
    if not DATA_AVAILABLE:
        raise RuntimeError("Routing rule data is unavailable")
    # Bound lexicon and hashing work independently of the accepted request size.
    text = "\n".join(m.text[: CONFIG.max_feature_characters] for m in chat.messages)
    text = text[: CONFIG.max_feature_characters].lower()
    cues = {k: float(any(w in text for w in words)) for k, words in CONFIG.lexicons.items()}
    task = next((k for k, v in cues.items() if v and k not in ("code", "reasoning")), "simple_qa")
    prompt = estimate_usage(chat, "").prompt_tokens
    values = {
        **cues,
        "prompt_tokens": float(prompt),
        "messages": float(len(chat.messages)),
        "max_tokens": float(chat.max_tokens or 0),
        "instructions": float(min(12, text.count("?") + text.count(";") + text.count("\n"))),
        "structured": float(bool(chat.response_format)),
        "long_context": float(prompt >= CONFIG.long_context_tokens),
        "long_output": float((chat.max_tokens or 0) >= CONFIG.long_output_tokens),
    }
    return Features(values, task, text)


def sparse_features(features: Features) -> dict[int, float]:
    words = WORDS.findall(features.text)
    result: dict[int, float] = {}
    for word in words + [a + " " + b for a, b in zip(words, words[1:], strict=False)]:
        index = int.from_bytes(hashlib.blake2s(word.encode(), digest_size=4).digest(), "little")
        index %= CONFIG.hashing_dimension
        result[index] = result.get(index, 0) + 1
    # Bounded term frequencies; engineered scales are fixed, never fitted on test.
    for index in result:
        result[index] = min(result[index], 8) / 8
    for offset, (key, value) in enumerate(sorted(features.engineered.items())):
        scale = 4096 if key in ("prompt_tokens", "max_tokens") else 12 if key == "messages" else 1
        result[CONFIG.hashing_dimension + offset] = min(value / scale, 16)
    return result


def feature_signature() -> str:
    config = CONFIG.model_dump(
        include={
            "feature_version",
            "hashing_dimension",
            "lexicons",
            "long_context_tokens",
            "long_output_tokens",
            "max_feature_characters",
        }
    )
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


ADAPTIVE_VERSION = "byok-rules-v2"


def adaptive_complexity(chat: ChatRequest) -> tuple[Tier, list[str]]:
    """Estimate task complexity independently of the generation allowance."""
    text = "\n".join(m.text for m in chat.messages if m.role == "user")[:16000].lower()
    if estimate_usage(chat, "").prompt_tokens >= CONFIG.long_context_tokens:
        return "medium", ["long_context"]
    if re.fullmatch(r"(?:what is |calculate )?\d+(?:\s*[+*/-]\s*\d+)+[?.]?", text.strip()):
        return "small", ["task_simple_arithmetic"]
    if re.fullmatch(
        r"(?:what is |define |what does )[a-z][a-z0-9 -]{1,80}?(?: mean)?[?.]?", text.strip()
    ) and not re.search(r"\b(complexity|compare|derive|prove|design|implement|calculate)\b", text):
        return "small", ["task_definition"]
    if re.search(
        r"\b(distributed systems?|system design|architecture|consensus|prove|derive|formal proof|"
        r"algorithmic complexity|trade-?offs|fault tolerance|differential equation|integral|"
        r"eigenvalue|derivative|dynamic programming|amortized analysis|deadlock|"
        r"distributed transaction)\b",
        text,
    ):
        return "powerful", ["task_complex_reasoning"]
    if re.search(
        r"\b(implement|debug|write (?:a |an )?(?:function|program|code)|coding|"
        r"algorithm|function|complexity|"
        r"analy[sz]e|compare|evaluate|solve|equation|optimize)\b",
        text,
    ):
        return "medium", ["task_coding_or_analysis"]
    if re.search(r"\b(summarize|summarise|summary)\b", text):
        return ("medium" if len(text) > 2000 else "small"), ["task_summarization"]
    if re.search(r"\b(calculate|arithmetic|multiply|divide|sum)\b|\d\s*[+*/=-]\s*\d", text):
        return "small", ["task_simple_arithmetic"]
    if re.search(r"\b(detailed|comprehensive|long-form|essay|[1-9]\d{3,} words)\b", text):
        return "medium", ["requested_detail"]
    return "small", ["task_simple_qa"]
