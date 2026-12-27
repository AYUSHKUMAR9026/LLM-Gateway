import time
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    model_validator,
)


class Message(BaseModel):
    model_config = ConfigDict(extra="ignore")
    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None

    @property
    def text(self) -> str:
        if isinstance(self.content, str):
            return self.content
        return "".join(
            str(p.get("text", "")) for p in self.content or [] if p.get("type") == "text"
        )


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    model: str = Field(min_length=1)
    messages: list[Message] = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    reasoning_effort: Literal["auto", "low", "medium", "high"] | None = None
    max_tokens: int | None = Field(default=None, gt=0)
    top_p: float | None = Field(default=None, ge=0, le=1)
    stop: str | list[str] | None = None
    stream: bool = False
    seed: int | None = None
    response_format: dict[str, Any] | None = None
    presence_penalty: float | None = Field(default=None, ge=-2, le=2)
    frequency_penalty: float | None = Field(default=None, ge=-2, le=2)
    user: str | None = None
    stream_options: dict[str, Any] | None = None
    _cache_input: dict[str, Any] = PrivateAttr(default_factory=dict)

    @property
    def cache_input(self) -> dict[str, Any]:
        return self._cache_input

    @model_validator(mode="wrap")
    @classmethod
    def preserve_cache_input(
        cls, value: Any, handler: ModelWrapValidatorHandler["ChatRequest"]
    ) -> "ChatRequest":
        result = handler(value)
        if isinstance(value, dict):
            result._cache_input = {k: v for k, v in value.items() if k != "cache_input"}
        return result


class Usage(BaseModel):
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


FinishReason = Literal["stop", "length", "tool_calls", "content_filter", "function_call"]


class AssistantMessage(BaseModel):
    role: Literal["assistant"] = "assistant"
    content: str | None = None


class Choice(BaseModel):
    index: int = 0
    message: AssistantMessage
    finish_reason: FinishReason


class NormalizedResponse(BaseModel):
    id: str
    object: Literal["chat.completion"] = "chat.completion"
    created: int = Field(default_factory=lambda: int(time.time()))
    model: str
    choices: list[Choice] = Field(min_length=1)
    usage: Usage
    cache_unsafe: bool = Field(default=False, exclude=True)

    @model_validator(mode="before")
    @classmethod
    def detect_tools(cls, value: Any) -> Any:
        if isinstance(value, dict):
            unsafe = contains_calls(value, "message")
            return {**value, "cache_unsafe": value.get("cache_unsafe", False) or bool(unsafe)}
        return value


def contains_calls(value: dict[str, Any], field: str) -> bool:
    choices = value.get("choices")
    return isinstance(choices, list) and any(
        isinstance(c, dict)
        and isinstance(c.get(field), dict)
        and bool(c[field].get("tool_calls") or c[field].get("function_call"))
        for c in choices
    )


class Delta(BaseModel):
    role: Literal["assistant"] | None = None
    content: str | None = None


class ChunkChoice(BaseModel):
    index: int = 0
    delta: Delta
    finish_reason: FinishReason | None = None


class NormalizedChunk(BaseModel):
    id: str
    object: Literal["chat.completion.chunk"] = "chat.completion.chunk"
    created: int = Field(default_factory=lambda: int(time.time()))
    model: str
    choices: list[ChunkChoice]
    usage: Usage | None = None
    cache_unsafe: bool = Field(default=False, exclude=True)

    @model_validator(mode="before")
    @classmethod
    def detect_tools(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                **value,
                "cache_unsafe": value.get("cache_unsafe", False) or contains_calls(value, "delta"),
            }
        return value
