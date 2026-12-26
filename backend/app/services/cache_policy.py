"""Versioned, tenant-scoped cache policy; semantic safety guards are extended in Phase 7."""

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.core.config import Settings
from app.schemas.chat import ChatRequest, NormalizedResponse
from app.services.cache_generations import ZERO_GENERATIONS, GenerationVector

KEY_VERSION = "v3"
PARAMETERS = (
    "temperature",
    "top_p",
    "max_tokens",
    "stop",
    "seed",
    "response_format",
    "presence_penalty",
    "frequency_penalty",
)


def request_parameters(request: ChatRequest) -> dict[str, Any]:
    parameters = {p: getattr(request, p) for p in PARAMETERS}
    if request.reasoning_effort is not None:
        parameters["reasoning_effort"] = request.reasoning_effort
    return parameters


def digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def parse_tags(header: str) -> tuple[tuple[str, ...], bool]:
    if not header:
        return (), True
    parts = header.split(",")
    if len(parts) > 5 or any(not re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", p.strip()) for p in parts):
        return (), False
    return tuple(sorted({p.strip().lower() for p in parts})), True


def legacy_request_key(request: ChatRequest, tenant: UUID, scope_key: str) -> str:
    """Control-plane deletion of pre-7B semantic rows at the default generation."""
    value = {
        "version": "v1",
        "tenant": str(tenant),
        "scope": scope_key,
        "model": request.model,
        "messages": [{"role": m.role, "content": m.content} for m in request.messages],
        "parameters": request_parameters(request),
    }
    return f"v1:{tenant}:{digest(value)}"


def keys(
    request: ChatRequest,
    tenant: UUID,
    scope_key: str,
    generations: GenerationVector = ZERO_GENERATIONS,
    tags: tuple[str, ...] = (),
    cache_version: str = "1",
    routing_policy: str = "",
    tier_hint: str = "",
    quality_profile: str = "unevaluated",
) -> tuple[str, str]:
    messages = [{"role": m.role, "content": m.content} for m in request.messages]
    canonical = {
        "version": KEY_VERSION,
        "tenant": str(tenant),
        "scope": scope_key,
        "model": request.model,
        "messages": messages,
        "parameters": request_parameters(request),
    }
    metadata = {
        "generations": generations.canonical(),
        "tags": list(tags),
        "cache_version": cache_version,
        "quality_profile": quality_profile,
    }
    if request.model == "auto":
        metadata.update(routing_policy=routing_policy, tier_hint=tier_hint)
    exact = f"{KEY_VERSION}:{tenant}:{digest({**canonical, **metadata})}"
    prior = list(messages)
    for i in range(len(prior) - 1, -1, -1):
        if prior[i]["role"] == "user":
            prior.pop(i)
            break
    # Existing semantic rows remain candidates at the default generation/version.
    context = {**canonical, "version": "v1", "messages": prior}
    if (
        generations != GenerationVector()
        or tags
        or cache_version != "1"
        or request.model == "auto"
        or quality_profile != "unevaluated"
    ):
        context.update(metadata)
    return exact, digest(context)


@dataclass(frozen=True)
class CachePolicy:
    lookup: bool
    store: bool
    semantic: bool
    scope_key: str = ""
    reason: str | None = None
    control: str = ""


def policy(
    request: ChatRequest, mode: str, scope: str, model_cache: bool, control: str, settings: Settings
) -> CachePolicy:
    raw = request.cache_input
    modalities = raw.get("modalities")
    control = control.strip().lower()
    if control not in ("", "no-cache", "no-store", "bypass"):
        logging.getLogger("gateway").warning("unknown_cache_control")
        control = ""
    reason = None
    if mode == "off":
        reason = "cache_disabled"
    elif not model_cache:
        reason = "model_cache_disabled"
    elif any(raw.get(k) for k in ("tools", "functions", "tool_choice", "function_call")):
        reason = "tools_present"
    elif any(
        m.role == "tool" or r.get("tool_calls") or r.get("function_call") or r.get("tool_call_id")
        for m, r in zip(
            request.messages, raw.get("messages", [{}] * len(request.messages)), strict=True
        )
    ):
        reason = "tool_results"
    elif any(
        not isinstance(m.content, str)
        and (
            not isinstance(m.content, list)
            or not m.content
            or any(p.get("type") != "text" or not isinstance(p.get("text"), str) for p in m.content)
        )
        for m in request.messages
    ):
        reason = "non_text_content"
    elif raw.get("n", 1) != 1:
        reason = "multiple_choices"
    elif raw.get("logprobs") or raw.get("top_logprobs"):
        reason = "logprobs"
    elif raw.get("audio") or (modalities is not None and modalities != ["text"]):
        reason = "audio"
    elif request.temperature is None:
        reason = "temperature_missing"
    elif request.temperature > settings.cache_max_temperature:
        reason = "temperature_too_high"
    elif scope == "user" and not request.user:
        reason = "scope_requires_user"
    elif any(len(m.text) > settings.cache_embedding_max_characters for m in request.messages):
        reason = "input_too_long"
    scope_key = request.user or "" if scope == "user" else ""
    semantic = (
        mode in ("semantic", "semantic_shadow")
        and request.messages[-1].role == "user"
        and all(m.role == "system" for m in request.messages[:-1])
    )
    return CachePolicy(
        not reason and control not in ("no-cache", "bypass"),
        not reason and control not in ("no-store", "bypass"),
        semantic,
        scope_key,
        reason,
        control,
    )


def storable(response: NormalizedResponse, max_bytes: int) -> str | None:
    if response.cache_unsafe:
        return "response_tools"
    if len(response.choices) != 1 or response.choices[0].finish_reason != "stop":
        return "response_finish_reason"
    if not response.choices[0].message.content or not response.choices[0].message.content.strip():
        return "response_empty"
    if len(response.model_dump_json().encode()) > max_bytes:
        return "response_too_large"
    return None
