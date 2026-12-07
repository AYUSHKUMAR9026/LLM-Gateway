from pathlib import Path

import pytest
from pydantic import ValidationError

from app.providers.errors import (
    ProviderAuthError,
    ProviderBadRequest,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
    from_status,
)
from app.registry.models import ModelRegistry
from app.schemas.chat import ChatRequest


def test_registry() -> None:
    registry = ModelRegistry.load(Path("models.yaml"))
    assert registry.resolve("mock-echo") == registry.resolve("mock/echo")
    with pytest.raises(KeyError):
        registry.resolve("missing")
    data = registry.model_dump()
    data["models"].append(data["models"][0])
    with pytest.raises(ValidationError, match="Duplicate"):
        ModelRegistry.model_validate(data)
    registry.models[0] = registry.models[0].model_copy(update={"enabled": False})
    with pytest.raises(KeyError):
        registry.resolve("mock-echo")


@pytest.mark.parametrize(
    "field,value",
    [("tier", "huge"), ("input_price_per_1m", -1), ("context_window", 0), ("provider", "unknown")],
)
def test_invalid_registry(field: str, value: object) -> None:
    data = ModelRegistry.load(Path("models.yaml")).model_dump()
    data["models"][0][field] = value
    with pytest.raises(ValidationError):
        ModelRegistry.model_validate(data)


@pytest.mark.parametrize(
    "status,expected,retryable",
    [
        (400, ProviderBadRequest, False),
        (401, ProviderAuthError, False),
        (403, ProviderAuthError, False),
        (408, ProviderTimeout, True),
        (429, ProviderRateLimited, True),
        (500, ProviderUnavailable, True),
        (504, ProviderTimeout, True),
    ],
)
def test_errors(status: int, expected: type[Exception], retryable: bool) -> None:
    error = from_status(status)
    assert isinstance(error, expected)
    assert error.upstream_status_code == status
    assert error.is_retryable == retryable


def test_extra_request_fields() -> None:
    request = ChatRequest.model_validate(
        {
            "model": "mock-echo",
            "messages": [{"role": "user", "content": "hello"}],
            "future_field": True,
        }
    )
    assert request.model == "mock-echo"


def test_registry_file_errors(tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("models: []", encoding="utf-8")
    with pytest.raises(ValidationError):
        ModelRegistry.load(path)
    with pytest.raises(FileNotFoundError):
        ModelRegistry.load(tmp_path / "missing.yaml")
