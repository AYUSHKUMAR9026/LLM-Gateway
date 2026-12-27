"""Resolve a request's effort for the actual provider model."""

from typing import Literal

from app.routing.features import TIERS, adaptive_complexity
from app.schemas.chat import ChatRequest

Effort = Literal["low", "medium", "high"]
EFFORTS: tuple[Effort, ...] = ("low", "medium", "high")


def effective_effort(chat: ChatRequest, provider: str, upstream_model: str) -> Effort | None:
    supported = (
        provider == "groq" and upstream_model in ("openai/gpt-oss-20b", "openai/gpt-oss-120b")
    ) or (provider == "gemini" and upstream_model == "gemini-3.8-flash")
    if not supported:
        return None
    if chat.reasoning_effort == "auto":
        tier, _ = adaptive_complexity(chat)
        return EFFORTS[TIERS.index(tier)]
    return chat.reasoning_effort
