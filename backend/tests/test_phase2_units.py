import json
import logging
from decimal import Decimal
from unittest.mock import patch

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.core.keys import generate_key, hash_key, key_prefix, verify_key
from app.core.logging import JsonFormatter
from app.db.models import Base
from app.schemas.chat import ChatRequest, Message
from app.services.cost import calculate_cost, estimate_tokens, estimate_usage


def test_keys() -> None:
    prefix, raw = generate_key()
    assert key_prefix(raw) == prefix
    assert len(raw.split("_", 2)[2]) >= 32
    assert key_prefix("lgw_bad_short") is None
    assert len(hash_key(raw, "secret")) == 64
    assert hash_key(raw, "secret") != hash_key(raw, "another")
    assert verify_key(raw, hash_key(raw, "secret"), "secret")
    assert not verify_key(raw + "x", hash_key(raw, "secret"), "secret")
    with patch("app.core.keys.hmac.compare_digest", return_value=True) as compare:
        assert verify_key(raw, "expected", "secret")
        compare.assert_called_once()


def test_tenant_keys_are_redacted_without_storing_raw_keys() -> None:
    _, raw = generate_key()
    record = logging.LogRecord("gateway", logging.INFO, "", 1, "request_complete", (), None)
    record.request_id = raw
    output = JsonFormatter([]).format(record)
    assert raw not in output
    assert json.loads(output)["request_id"] == "[REDACTED]"


@pytest.mark.parametrize(
    "prompt,completion,a,b,expected",
    [
        (0, 0, "0.1", "0.2", "0.00000000"),
        (1_000_000, 2_000_000, "0.15", "0.60", "1.35000000"),
        (1, 0, "0.005", "0", "0.00000001"),
        (10**12, 10**12, "0.123456789", "0.987654321", "1111111.11000000"),
        (50, 20, "1.23", "4.56", "0.00015270"),
    ],
)
def test_cost(prompt: int, completion: int, a: str, b: str, expected: str) -> None:
    assert calculate_cost(prompt, completion, Decimal(a), Decimal(b)) == Decimal(expected)


@pytest.mark.parametrize(
    "prompt,completion,price", [(-1, 0, "1"), (0, -1, "1"), (1, 1, "NaN"), (1, 1, "-1")]
)
def test_invalid_cost(prompt: int, completion: int, price: str) -> None:
    with pytest.raises(ValueError):
        calculate_cost(prompt, completion, Decimal(price), Decimal(0))


def test_estimate() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("hello") == 2
    assert estimate_tokens("😀") == 1
    request = ChatRequest(model="mock-echo", messages=[Message(role="user", content="hello")])
    assert estimate_usage(request, "hi").total_tokens == 9
    assert set(Base.metadata.tables) == {
        "tenants",
        "api_keys",
        "request_logs",
        "request_attempts",
        "budget_events",
        "cache_entries",
        "cache_generations",
        "cache_invalidations",
        "request_cascade_steps",
        "judge_calls",
        "admin_users",
        "admin_sessions",
        "admin_audit_log",
        "usage_rollups_hourly",
        "rollup_processed_logs",
        "rollup_dirty_hours",
        "dashboard_rollup_state",
        "customer_users",
        "tenant_memberships",
        "customer_sessions",
        "customer_action_tokens",
        "provider_connections",
    }


@pytest.mark.parametrize("env", ["production", "test"])
def test_secrets(env: str) -> None:
    with pytest.raises(ValidationError, match="strong secrets"):
        Settings.model_validate({"app_env": env})
    settings = Settings.model_validate(
        {
            "app_env": env,
            "admin_token": SecretStr("fixture-admin-secret-AbCdEf-0123456789"),
            "key_hash_secret": SecretStr("fixture-hash-secret-GhIjKl-9876543210"),
            "database_url": SecretStr("postgresql+asyncpg://test:fixture@localhost/test"),
        }
    )
    assert settings.app_env == env


@pytest.mark.parametrize("field", ["admin_token", "key_hash_secret"])
@pytest.mark.parametrize("weak", ["", "short", "dev-admin-token", "dev-key-hash-secret"])
def test_each_production_secret_is_required(field: str, weak: str) -> None:
    values = {"app_env": "production", "admin_token": "a" * 40, "key_hash_secret": "b" * 40}
    values[field] = weak
    with pytest.raises(ValidationError, match="strong secrets") as error:
        Settings.model_validate(values)
    assert "a" * 40 not in str(error.value) and "b" * 40 not in str(error.value)
