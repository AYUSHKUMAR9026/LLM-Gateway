from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.providers.base import ProviderRequest
from app.providers.mock import MockProvider
from app.schemas.chat import (
    ChatRequest,
    Message,
    NormalizedChunk,
    NormalizedResponse,
    contains_calls,
)
from app.services.cache_policy import KEY_VERSION, keys, policy, storable

BODY: dict[str, Any] = {
    "model": "alias",
    "messages": [{"role": "system", "content": "system"}, {"role": "user", "content": "Hello"}],
    "temperature": 0.1,
}


def test_auto_routing_and_quality_namespaces() -> None:
    tenant = uuid4()
    request = ChatRequest(**{**BODY, "model": "auto"})
    baseline = keys(request, tenant, "", routing_policy="cost")
    assert baseline[0].startswith("v3:")
    for changes in (
        {"routing_policy": "quality"},
        {"routing_policy": "balanced"},
        {"routing_policy": "cost", "tier_hint": "small"},
        {"routing_policy": "cost", "quality_profile": "on:evaluator-v1:accept:off"},
        {"routing_policy": "cost", "quality_profile": "on:evaluator-v1:escalate:off"},
        {"routing_policy": "cost", "quality_profile": "on:evaluator-v1:accept:sampled"},
    ):
        changed = keys(
            request,
            tenant,
            "",
            routing_policy=changes.get("routing_policy", ""),
            tier_hint=changes.get("tier_hint", ""),
            quality_profile=changes.get("quality_profile", "unevaluated"),
        )
        assert changed[0] != baseline[0]
        assert changed[1] != baseline[1]  # Semantic candidates must be isolated too.


def test_explicit_models_ignore_routing_identity() -> None:
    tenant = uuid4()
    request = ChatRequest(**BODY)
    assert keys(request, tenant, "") == keys(
        request, tenant, "", routing_policy="quality", tier_hint="powerful"
    )


def test_versioned_keys_and_context() -> None:
    tenant = uuid4()
    original = ChatRequest(**BODY)
    changed = ChatRequest(**{**BODY, "stream": True, "user": "ignored", "unknown": 1})
    key, fingerprint = keys(original, tenant, "")
    assert key.startswith(KEY_VERSION + ":")
    assert keys(changed, tenant, "") == (key, fingerprint)
    assert keys(ChatRequest(**dict(reversed(list(BODY.items())))), tenant, "") == (key, fingerprint)
    different = ChatRequest(
        **{**BODY, "messages": [BODY["messages"][0], {"role": "user", "content": "other"}]}
    )
    assert keys(different, tenant, "")[0] != key
    assert keys(different, tenant, "")[1] == fingerprint
    for change in (
        {"model": "other"},
        {"seed": 1},
        {"max_tokens": 5},
        {"stop": ["x"]},
        {"response_format": {"type": "json_object"}},
        {"top_p": 0.5},
        {"presence_penalty": 1},
        {"frequency_penalty": 1},
        {"reasoning_effort": "low"},
    ):
        assert keys(ChatRequest(**{**BODY, **change}), tenant, "")[0] != key
    low = keys(ChatRequest(**{**BODY, "reasoning_effort": "low"}), tenant, "")
    high = keys(ChatRequest(**{**BODY, "reasoning_effort": "high"}), tenant, "")
    assert low[0] != high[0] and low[1] != high[1]
    assert keys(ChatRequest(**{**BODY, "reasoning_effort": None}), tenant, "") == (key, fingerprint)
    assert keys(original, uuid4(), "")[0] != key
    assert keys(original, tenant, "user")[0] != key
    multi = ChatRequest(
        **{
            **BODY,
            "messages": [
                *BODY["messages"],
                {"role": "assistant", "content": "prior"},
                {"role": "user", "content": "last"},
            ],
        }
    )
    assert keys(multi, tenant, "")[1] != fingerprint


def test_text_parts_preserved_in_key() -> None:
    tenant = uuid4()
    parts = ChatRequest(
        **{**BODY, "messages": [{"role": "user", "content": [{"type": "text", "text": "Hello"}]}]}
    )
    assert policy(parts, "exact", "tenant", True, "", Settings()).lookup
    plain = ChatRequest(**{**BODY, "messages": [{"role": "user", "content": "Hello"}]})
    assert keys(parts, tenant, "")[0] != keys(plain, tenant, "")[0]


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"tools": [{}]}, "tools_present"),
        ({"functions": [{}]}, "tools_present"),
        ({"messages": [{"role": "tool", "content": "result"}]}, "tool_results"),
        (
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "image_url", "image_url": {"url": "https://example.test"}}
                        ],
                    }
                ]
            },
            "non_text_content",
        ),
        ({"n": 2}, "multiple_choices"),
        ({"logprobs": True}, "logprobs"),
        ({"audio": {"voice": "v"}}, "audio"),
        ({"modalities": ["audio"]}, "audio"),
        ({"modalities": 42}, "audio"),
        ({"temperature": None}, "temperature_missing"),
        ({"temperature": 1}, "temperature_too_high"),
        ({"messages": [{"role": "user", "content": "x" * 8193}]}, "input_too_long"),
    ],
)
def test_policy_skip_matrix(change: dict[str, object], reason: str) -> None:
    request = ChatRequest(**{**BODY, **change, "cache_input": {}})
    result = policy(request, "semantic", "tenant", True, "", Settings())
    assert result.reason == reason and not result.lookup and not result.store


@pytest.mark.parametrize(
    "control,lookup,store",
    [
        ("", True, True),
        ("no-cache", False, True),
        ("no-store", True, False),
        ("bypass", False, False),
        ("unknown", True, True),
    ],
)
def test_controls_and_scopes(control: str, lookup: bool, store: bool) -> None:
    request = ChatRequest(**BODY)
    result = policy(request, "semantic", "tenant", True, control, Settings())
    assert (result.lookup, result.store, result.semantic) == (lookup, store, True)
    assert policy(request, "off", "tenant", True, control, Settings()).reason == "cache_disabled"
    assert (
        policy(request, "exact", "tenant", False, control, Settings()).reason
        == "model_cache_disabled"
    )
    assert (
        policy(request, "exact", "user", True, control, Settings()).reason == "scope_requires_user"
    )
    scoped = policy(
        ChatRequest(**{**BODY, "user": "alice"}), "semantic", "user", True, control, Settings()
    )
    assert scoped.scope_key == "alice"
    multi = ChatRequest(
        **{
            **BODY,
            "messages": [
                *BODY["messages"],
                {"role": "assistant", "content": "prior"},
                {"role": "user", "content": "last"},
            ],
        }
    )
    assert not policy(multi, "semantic", "tenant", True, "", Settings()).semantic


def test_response_rules() -> None:
    response = MockProvider().response(ProviderRequest(ChatRequest(**BODY), "echo"))
    assert storable(response, 262144) is None
    assert storable(response, 1) == "response_too_large"
    assert storable(response.model_copy(update={"cache_unsafe": True}), 262144) == "response_tools"
    for reason in ("length", "content_filter", "tool_calls", "function_call"):
        changed = response.model_copy(
            update={"choices": [response.choices[0].model_copy(update={"finish_reason": reason})]}
        )
        assert storable(changed, 262144) == "response_finish_reason"
    empty = response.model_copy(
        update={
            "choices": [
                response.choices[0].model_copy(
                    update={
                        "message": response.choices[0].message.model_copy(update={"content": " "})
                    }
                )
            ]
        }
    )
    assert storable(empty, 262144) == "response_empty"


def test_raw_input_is_private_and_tool_detection() -> None:
    request = ChatRequest(**{**BODY, "tools": [{}], "cache_input": {}})
    assert request.cache_input["tools"] == [{}]
    assert "cache_input" not in request.model_dump()
    assert "cache_input" not in ChatRequest.model_json_schema()["properties"]
    assert ChatRequest.model_validate(request) is request
    assert Message(role="user", content=[{"type": "text", "text": "text"}]).text == "text"
    assert Message(role="assistant", content=None).text == ""
    data = MockProvider().response(ProviderRequest(ChatRequest(**BODY), "echo")).model_dump()
    data["choices"][0]["message"]["tool_calls"] = [{}]
    assert NormalizedResponse.model_validate(data).cache_unsafe
    assert not contains_calls({"choices": None}, "message")
    assert not contains_calls({"choices": [{"message": None}]}, "message")
    for model in (NormalizedResponse, NormalizedChunk):
        with pytest.raises(ValidationError):
            model.model_validate(None)
