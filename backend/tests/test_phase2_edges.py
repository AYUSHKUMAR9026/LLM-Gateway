from collections.abc import AsyncGenerator
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError
from test_api import BODY
from test_logging import logs
from test_tenants import admin_headers, app_of, create_key, create_tenant

from app.core.config import Settings
from app.db.session import Database
from app.providers.base import ProviderRequest
from app.providers.mock import MockProvider
from app.schemas.chat import ChunkChoice, Delta, NormalizedChunk


async def test_db_health_failure(settings: Settings) -> None:
    database = Database(settings)
    try:
        assert await database.ready()
        with patch.object(database, "sessions", side_effect=SQLAlchemyError("offline")):
            assert not await database.ready()
    finally:
        await database.close()


def test_generated_prefix_collision(client: TestClient) -> None:
    tenant = create_tenant(client)
    key = create_key(client, tenant["id"])
    with patch("app.services.admin.generate_key", return_value=(key["key_prefix"], key["key"])):
        response = client.post(
            f"/admin/tenants/{tenant['id']}/keys", headers=admin_headers(client), json={}
        )
    assert response.status_code == 409
    assert "key_hash" not in response.text


class UnexpectedStream(MockProvider):
    async def stream(self, request: ProviderRequest) -> AsyncGenerator[NormalizedChunk, None]:
        yield NormalizedChunk(
            id="test", model="echo", choices=[ChunkChoice(delta=Delta(content="Hi"))]
        )
        raise RuntimeError("sensitive upstream error")


def test_unexpected_stream_partial_tokens(client: TestClient, auth: dict[str, str]) -> None:
    app_of(client).state.gateway.providers["mock"] = UnexpectedStream()
    response = client.post("/v1/chat/completions", headers=auth, json={**BODY, "stream": True})
    assert response.status_code == 200
    assert "internal_error" in response.text and "sensitive" not in response.text
    (row,) = logs(client)
    assert row.status == "error" and row.error_type == "internal_error"
    assert row.http_status == 200 and row.completion_tokens == 0 and row.usage_estimated
