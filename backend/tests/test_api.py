import json
import logging
from typing import Any, cast

import pytest
from conftest import TEST_KEY
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openai import OpenAI

from app.core.config import Settings
from app.core.logging import JsonFormatter
from app.main import create_app
from app.providers.base import ProviderRequest
from app.providers.mock import MockProvider
from app.schemas.chat import NormalizedResponse

BODY: dict[str, Any] = {"model": "mock-echo", "messages": [{"role": "user", "content": "Hello"}]}


def test_complete(client: TestClient, auth: dict[str, str]) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={**BODY, "extra": 1},
        headers={**auth, "X-Request-ID": "test-id"},
    )
    assert response.status_code == 200
    assert response.headers["x-request-id"] == "test-id"
    result = response.json()
    assert result["object"] == "chat.completion"
    assert result["choices"][0]["message"]["content"] == "Mock response: Hello"
    assert result["model"] == "mock-echo"
    assert result["usage"]["total_tokens"] > 0


def test_stream(client: TestClient, auth: dict[str, str]) -> None:
    with client.stream(
        "POST", "/v1/chat/completions", json={**BODY, "stream": True}, headers=auth
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        frames = [line for line in response.iter_lines() if line]
    assert frames[-1] == "data: [DONE]"
    chunks = [json.loads(line.removeprefix("data: ")) for line in frames[:-1]]
    assert all(c["object"] == "chat.completion.chunk" for c in chunks)
    assert all(c["model"] == "mock-echo" for c in chunks)
    assert "".join(c["choices"][0]["delta"].get("content", "") for c in chunks if c["choices"]) == (
        "Mock response: Hello"
    )


@pytest.mark.parametrize(
    "model,status",
    [
        ("missing", 404),
        ("mock/echo", 200),
        ("mock-echo", 200),
        ("mock-echo:unknown", 404),
        ("mock-echo:", 404),
        ("missing:timeout", 404),
        ("openai/gpt-4o-mini:timeout", 404),
        ("openai/gpt-4o-mini", 503),
    ],
)
def test_resolution(client: TestClient, auth: dict[str, str], model: str, status: int) -> None:
    response = client.post("/v1/chat/completions", json={**BODY, "model": model}, headers=auth)
    assert response.status_code == status
    if status != 200:
        assert "error" in response.json()


@pytest.mark.parametrize(
    "authorization", [None, "Bearer wrong", "Basic test-master-key", "Bearer", "Bearer a b", ""]
)
@pytest.mark.parametrize("path", ["/v1/models", "/v1/chat/completions"])
def test_auth(client: TestClient, authorization: str | None, path: str) -> None:
    headers = {"Authorization": authorization} if authorization is not None else {}
    response = (
        client.get(path, headers=headers)
        if path.endswith("models")
        else client.post(path, headers=headers, json=BODY)
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert response.headers["X-Request-ID"]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {**BODY, "messages": []},
        {**BODY, "max_tokens": 0},
        {**BODY, "temperature": 3},
        {**BODY, "top_p": -1},
        {**BODY, "messages": [{"role": "invalid", "content": "x"}]},
    ],
)
def test_validation(client: TestClient, auth: dict[str, str], body: dict[str, Any]) -> None:
    response = client.post("/v1/chat/completions", json=body, headers=auth)
    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"


def test_invalid_json_and_http_errors(client: TestClient, auth: dict[str, str]) -> None:
    response = client.post("/v1/chat/completions", content="{bad", headers=auth)
    assert response.status_code == 400 and "error" in response.json()
    for path, expected in (("/missing", 404), ("/v1/models", 405)):
        response = client.post(path, headers=auth)
        assert response.status_code == expected and "error" in response.json()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "failure,status,code",
    [
        ("timeout", 503, "provider_unavailable"),
        ("rate_limit", 503, "provider_unavailable"),
        ("unavailable", 503, "provider_unavailable"),
        ("bad_request", 400, "provider_bad_request"),
        ("auth_error", 503, "provider_unavailable"),
        ("typo", 400, "provider_bad_request"),
    ],
)
def test_failure_mapping(
    client: TestClient, auth: dict[str, str], stream: bool, failure: str, status: int, code: str
) -> None:
    response = client.post(
        "/v1/chat/completions",
        json={**BODY, "stream": stream},
        headers={**auth, "X-Mock-Failure": failure},
    )
    assert response.status_code == status
    assert response.json()["error"]["code"] == code


def test_suffix_and_malformed_stream(client: TestClient, auth: dict[str, str]) -> None:
    response = client.post(
        "/v1/chat/completions", json={**BODY, "model": "mock/echo:timeout"}, headers=auth
    )
    assert response.status_code == 503
    response = client.post(
        "/v1/chat/completions",
        json={**BODY, "stream": True},
        headers={**auth, "X-Mock-Failure": "malformed_stream"},
    )
    assert response.status_code == 200  # Headers were sent before the protocol failure.
    assert '"code":"provider_error"' in response.text
    assert response.text.endswith("data: [DONE]\n\n")
    response = client.post(
        "/v1/chat/completions", json=BODY, headers={**auth, "X-Mock-Failure": "malformed_stream"}
    )
    assert response.status_code == 503


def test_health_models_and_lifespan(client: TestClient, auth: dict[str, str]) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz").json()
    assert ready["providers"]["mock"]["configured"]
    assert not ready["providers"]["openai"]["configured"]
    response = client.get("/v1/models", headers=auth)
    assert response.json()["object"] == "list"
    assert "mock-echo" in [m["id"] for m in response.json()["data"]]


def test_official_openai_client(client: TestClient) -> None:
    sdk = OpenAI(base_url="http://testserver/v1", api_key=TEST_KEY, http_client=client)
    result = sdk.chat.completions.create(
        model="mock-echo", messages=[{"role": "user", "content": "Hi"}]
    )
    assert result.choices[0].message.content == "Mock response: Hi"
    chunks = list(
        sdk.chat.completions.create(
            model="mock/echo", messages=[{"role": "user", "content": "Hi"}], stream=True
        )
    )
    assert (
        "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
        == "Mock response: Hi"
    )
    assert sdk.models.list().data[0].id == "mock-echo"


class ExplodingProvider(MockProvider):
    async def complete(self, request: ProviderRequest) -> NormalizedResponse:
        raise RuntimeError("secret test-master-key")


def test_unexpected_error(client: TestClient, auth: dict[str, str]) -> None:
    cast(FastAPI, client.app).state.gateway.providers["mock"] = ExplodingProvider()
    response = client.post(
        "/v1/chat/completions", json=BODY, headers={**auth, "X-Request-ID": "fail-id"}
    )
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert response.headers["x-request-id"] == "fail-id"
    assert "secret" not in response.text


def test_logging_redacts_keys() -> None:
    record = logging.LogRecord("gateway", logging.INFO, "", 1, "key=abc-secret", (), None)
    record.request_id = "id-1"
    output = JsonFormatter(["abc-secret"]).format(record)
    assert "abc-secret" not in output
    assert json.loads(output)["request_id"] == "id-1"
    # Short secrets containing JSON punctuation must not corrupt the log structure.
    assert json.loads(JsonFormatter([":"]).format(record))["event"] == "key=abc-secret"


def test_invalid_registry_fails_startup(settings: Settings, tmp_path: Any) -> None:
    settings.models_path = tmp_path / "missing.yaml"
    with pytest.raises(FileNotFoundError), TestClient(create_app(settings)):
        pass


def test_http_client_closes(settings: Settings) -> None:
    app = create_app(settings)
    with TestClient(app):
        upstream = app.state.http_client
        assert not upstream.is_closed
    assert upstream.is_closed
