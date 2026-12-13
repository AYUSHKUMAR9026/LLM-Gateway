import asyncio
import os
import sys
from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text

from app.core.config import Settings
from app.core.keys import hash_key
from app.db.models import Base
from app.db.session import Database
from app.main import create_app
from app.repositories.keys import KeyRepository
from app.repositories.tenants import TenantRepository

TEST_KEY = "lgw_testkey1_" + "a" * 43


@pytest.fixture(scope="session", autouse=True)
def vector_extension() -> None:
    async def install() -> None:
        config = Settings(
            database_url=SecretStr(
                os.getenv(
                    "TEST_DATABASE_URL",
                    "postgresql+asyncpg://gateway:gateway-dev-password@127.0.0.1:55432/gateway_test",
                )
            )
        )
        database = Database(config)
        try:
            async with database.engine.begin() as connection:
                await connection.execute(
                    text("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
                )
        finally:
            await database.close()

    asyncio.run(install())


# asyncpg connection shutdown must use a selector loop on Windows test runners.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


@pytest.fixture
def settings() -> Iterator[Settings]:
    config = Settings(
        app_env="test",
        admin_token=SecretStr("test-admin-" + "a" * 32),
        key_hash_secret=SecretStr("test-hash-" + "b" * 32),
        database_url=SecretStr(
            os.getenv(
                "TEST_DATABASE_URL",
                "postgresql+asyncpg://gateway:gateway-dev-password@127.0.0.1:55432/gateway_test",
            )
        ),
        db_schema="test_" + uuid4().hex,
        usage_flush_interval=0.01,
        openai_api_key=None,
        groq_api_key=None,
        gemini_api_key=None,
        mock_latency_ms=0,
        metrics_port=0,
        metrics_enabled=False,
        cache_embedder="fake",
    )

    async def prepare() -> None:
        database = Database(config)
        try:
            async with database.engine.begin() as connection:
                await connection.execute(text(f'CREATE SCHEMA "{config.db_schema}"'))
                await connection.run_sync(Base.metadata.create_all)
            async with database.sessions.begin() as session:
                tenant = await TenantRepository(session).create(name="Test", slug="test")
                await KeyRepository(session).create(
                    tenant.id,
                    "test",
                    "testkey1",
                    hash_key(TEST_KEY, config.key_hash_secret.get_secret_value()),
                )
        finally:
            await database.close()

    asyncio.run(asyncio.wait_for(prepare(), 30))
    yield config

    async def cleanup() -> None:
        database = Database(config)
        try:
            async with database.engine.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{config.db_schema}" CASCADE'))
        finally:
            await database.close()

    asyncio.run(asyncio.wait_for(cleanup(), 30))


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture
def auth() -> dict[str, str]:
    return {"Authorization": "Bearer " + TEST_KEY}
