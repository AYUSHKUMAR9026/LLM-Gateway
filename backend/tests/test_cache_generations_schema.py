import asyncio
import os
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from test_tenants import admin_headers, app_of

from alembic import command
from app.core.config import Settings
from app.db.session import Database
from app.registry.models import ModelRegistry


def test_phase7b_migration_preserves_legacy_rows(settings: Settings) -> None:
    schema = "migration_" + uuid4().hex
    config = settings.model_copy(update={"db_schema": schema})
    identity = uuid4()

    async def execute(sql: str) -> list[tuple[object, ...]]:
        db = Database(config)
        try:
            async with db.engine.begin() as connection:
                result = await connection.execute(text(sql))
                return [tuple(row) for row in result] if result.returns_rows else []
        finally:
            await db.close()

    asyncio.run(execute(f'CREATE SCHEMA "{schema}"'))
    alembic = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    try:
        with patch.dict(
            os.environ,
            {
                "DB_SCHEMA": schema,
                "DATABASE_URL": settings.database_url.get_secret_value(),
            },
        ):
            command.upgrade(alembic, "0007")
            asyncio.run(
                execute(f"""
                INSERT INTO tenants(id,name,slug) VALUES ('{identity}', 'Legacy','legacy');
            """)
            )
            asyncio.run(
                execute(f"""
                INSERT INTO cache_entries(id,tenant_id,scope_key,model_alias,
                    context_fingerprint,request_hash,embedding_model,embedding,response,
                    prompt_tokens,completion_tokens,original_cost,original_provider,
                    original_model,expires_at,size_bytes,source_request_id)
                VALUES ('{identity}','{identity}','','legacy','ctx','hash','fake',
                    ARRAY[1.0] || array_fill(0.0, ARRAY[383]), '{{}}',1,1,0,'mock','echo',
                    now()+interval '1 day',100,'{identity}')
            """)
            )
            for _ in range(2):
                command.upgrade(alembic, "head")
                assert asyncio.run(
                    execute("""
                    SELECT generation_global,generation_tenant,generation_model,
                        generation_tags,tags,cache_version,freshness_class,lexicon_version,
                        ttl_seconds_used FROM cache_entries
                """)
                ) == [(0, 0, 0, {}, [], "1", "stable", "legacy", None)]
                assert asyncio.run(
                    execute("""
                    SELECT freshness_policy,cache_max_ttl_seconds,
                        allow_self_service_invalidation FROM tenants
                """)
                ) == [("standard", None, True)]
                # NULL global tenant ids must still enforce uniqueness.
                asyncio.run(
                    execute(f"""
                    INSERT INTO cache_generations(id,scope_type) VALUES ('{identity}','global')
                    ON CONFLICT ON CONSTRAINT uq_cache_generation
                    DO UPDATE SET generation=cache_generations.generation+1
                """)
                )
                asyncio.run(
                    execute(f"""
                    INSERT INTO cache_generations(id,scope_type) VALUES ('{uuid4()}','global')
                    ON CONFLICT ON CONSTRAINT uq_cache_generation
                    DO UPDATE SET generation=cache_generations.generation+1
                """)
                )
                assert asyncio.run(execute("SELECT generation FROM cache_generations")) == [(1,)]
                command.downgrade(alembic, "0007")
                assert asyncio.run(execute("SELECT request_hash FROM cache_entries")) == [("hash",)]
            command.upgrade(alembic, "head")
    finally:
        asyncio.run(execute(f'DROP SCHEMA "{schema}" CASCADE'))


def test_freshness_settings_patch_evicts_auth(client: TestClient, auth: dict[str, str]) -> None:
    state = app_of(client).state
    assert client.portal is not None
    assert client.get("/v1/models", headers=auth).status_code == 200
    tenant = client.get("/admin/tenants", headers=admin_headers(client)).json()["data"][0]["id"]
    path = f"/admin/tenants/{tenant}/cache"
    changes = {
        "freshness_policy": "strict",
        "cache_max_ttl_seconds": 60,
        "allow_self_service_invalidation": False,
    }
    result = client.patch(path, headers=admin_headers(client), json=changes)
    assert result.status_code == 200, result.text
    for name, value in changes.items():
        assert result.json()[name] == value
    assert client.get("/v1/models", headers=auth).status_code == 200
    snapshots = list(state.authenticator.cache.values())
    assert snapshots
    for name, value in changes.items():
        assert getattr(snapshots[0][1].context, name) == value
    for invalid in (
        {"freshness_policy": "invalid"},
        {"freshness_policy": None},
        {"cache_max_ttl_seconds": 0},
        {"cache_max_ttl_seconds": 31536001},
        {"allow_self_service_invalidation": None},
    ):
        assert client.patch(path, headers=admin_headers(client), json=invalid).status_code == 400
    assert (
        client.patch(
            path, headers=admin_headers(client), json={"cache_max_ttl_seconds": None}
        ).json()["cache_max_ttl_seconds"]
        is None
    )


def test_model_cache_settings_validated_at_startup(settings: Settings) -> None:
    model = ModelRegistry.load(settings.models_path).models[0]
    assert model.cache_version == "1" and model.cache_ttl_seconds is None
    for changes in (
        {"cache_version": ""},
        {"cache_version": 1},
        {"cache_ttl_seconds": 0},
        {"cache_ttl_seconds": 31536001},
    ):
        with pytest.raises(ValidationError):
            type(model).model_validate({**model.model_dump(), **changes})
    changed = type(model).model_validate(
        {**model.model_dump(), "cache_version": "2", "cache_ttl_seconds": 60}
    )
    assert changed.cache_version == "2" and changed.cache_ttl_seconds == 60
