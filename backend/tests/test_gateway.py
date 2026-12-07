import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from app.core.config import Settings
from app.providers.registry import build_providers
from app.registry.models import ModelRegistry
from app.schemas.chat import ChatRequest, Message
from app.services.gateway import Gateway


@pytest.mark.parametrize("stream", [False, True])
@respx.mock
async def test_only_model_changes_provider(stream: bool) -> None:
    settings = Settings(
        openai_api_key=SecretStr("openai-test"),
        groq_api_key=SecretStr("groq-test"),
        gemini_api_key=SecretStr("gemini-test"),
    )
    urls = [settings.openai_base_url, settings.groq_base_url, settings.gemini_base_url]
    routes = []
    for url in urls:
        payload: dict[str, Any] = {
            "id": "test",
            "model": "upstream",
            "choices": [{"index": 0, "finish_reason": "stop"}],
        }
        if stream:
            payload["choices"][0]["delta"] = {"role": "assistant", "content": "Hi"}
            response = httpx.Response(200, text=f"data: {json.dumps(payload)}\n\ndata: [DONE]\n\n")
        else:
            payload["choices"][0]["message"] = {"role": "assistant", "content": "Hi"}
            payload["usage"] = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
            response = httpx.Response(200, json=payload)
        routes.append(respx.post(url + "/chat/completions").mock(return_value=response))
    async with httpx.AsyncClient(verify=False) as client:
        gateway = Gateway(
            ModelRegistry.load(Path("models.yaml")), build_providers(settings, client)
        )
        for model in (
            "mock/echo",
            "openai/gpt-4o-mini",
            "groq/llama-3.3-70b-versatile",
            "gemini/gemini-2.5-flash",
        ):
            request = ChatRequest(model=model, messages=[Message(role="user", content="Hi")])
            if stream:
                failure = "timeout" if not model.startswith("mock/") else None
                results = [chunk async for chunk in gateway.stream(request, failure)]
                assert all(chunk.model == model for chunk in results)
            else:
                result = await gateway.complete(request)
                assert result.model == model
    assert all(route.call_count == 1 for route in routes)


async def test_colon_in_registered_upstream_id() -> None:
    models = ModelRegistry.load(Path("models.yaml"))
    models.models[0] = models.models[0].model_copy(update={"upstream_model": "echo:v1"})
    async with httpx.AsyncClient(verify=False) as client:
        gateway = Gateway(
            models,
            build_providers(
                Settings(openai_api_key=None, groq_api_key=None, gemini_api_key=None), client
            ),
        )
        request = ChatRequest(model="mock/echo:v1", messages=[Message(role="user", content="Hi")])
        assert (await gateway.complete(request)).model == request.model
