"""Versioned English request heuristics and bounded TTL selection; no external I/O."""

import json
import random
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from app.core.auth import AuthContext
from app.core.config import Settings

FreshnessClass = Literal["volatile", "semi_volatile", "stable"]
LEXICON = Path(__file__).with_name("data") / "freshness_v1.json"


class FreshnessClassifier:
    def __init__(self, path: Path = LEXICON, *, year_window: int = 1) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        self.version: str = data["version"]
        self.year_window = year_window
        self.code = re.compile(data["code"])
        self.non_temporal = [re.compile(p, re.I) for p in data["non_temporal"]]
        self.volatile = [re.compile(p, re.I) for p in data["volatile"]]
        self.semi = [re.compile(p, re.I) for p in data["semi_volatile"]]
        self.year = re.compile(data["year"])
        self.historical = re.compile(data["historical"], re.I)

    def classify(self, text: str, *, year: int | None = None) -> FreshnessClass:
        prose = self.code.sub(" ", text)
        for exception in self.non_temporal:
            prose = exception.sub(" ", prose)
        if any(pattern.search(prose) for pattern in self.volatile):
            return "volatile"
        if any(pattern.search(prose) for pattern in self.semi):
            return "semi_volatile"
        if not self.historical.search(prose):
            current_year = year if year is not None else datetime.now(UTC).year
            if any(
                abs(int(value) - current_year) <= self.year_window
                for value in self.year.findall(prose)
            ):
                return "semi_volatile"
        return "stable"


def skip_reason(classification: FreshnessClass, policy: str) -> str | None:
    if policy != "off":
        if classification == "volatile":
            return "freshness_volatile"
        if classification == "semi_volatile" and policy == "strict":
            return "freshness_strict"
    return None


def ttl_seconds(
    context: AuthContext,
    settings: Settings,
    classification: FreshnessClass,
    model_ttl: int | None = None,
    request_ttl: str = "",
    *,
    jitter: float | None = None,
) -> int:
    base = context.cache_ttl_seconds or settings.cache_default_ttl_seconds
    if context.freshness_policy != "off" and classification == "semi_volatile":
        base = min(base, settings.cache_semi_volatile_ttl_seconds)
    cap = min(
        settings.cache_max_ttl_seconds,
        context.cache_max_ttl_seconds or settings.cache_max_ttl_seconds,
    )
    if model_ttl is not None:
        base = min(base, model_ttl)
        cap = min(cap, model_ttl)
    try:
        shortening = int(request_ttl)
    except ValueError:
        shortening = 0
    # Header is a hard ceiling, applied after jitter, and cannot increase the base.
    if shortening > 0:
        cap = min(cap, shortening)
    base = min(base, cap)
    if context.freshness_policy != "off" and classification == "semi_volatile":
        cap = min(cap, settings.cache_semi_volatile_ttl_seconds)
    return max(1, min(cap, int(base * (random.uniform(0.9, 1.1) if jitter is None else jitter))))
