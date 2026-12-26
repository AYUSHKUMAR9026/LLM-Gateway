import secrets
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.services.credential_encryption import CredentialEncryption


def test_authenticated_encryption_and_rotation() -> None:
    tenant, connection = uuid4(), uuid4()
    key = secrets.token_bytes(32)
    crypto = CredentialEncryption({1: key}, 1)
    plaintext = "provider-api-key-for-testing"
    ciphertext = crypto.encrypt(plaintext, tenant, connection, "gemini")
    assert plaintext not in ciphertext
    assert ciphertext != crypto.encrypt(plaintext, tenant, connection, "gemini")
    assert crypto.decrypt(ciphertext, tenant, connection, "gemini", 1) == plaintext
    for other_tenant, other_connection, other_provider in (
        (uuid4(), connection, "gemini"),
        (tenant, uuid4(), "gemini"),
        (tenant, connection, "groq"),
    ):
        with pytest.raises(ValueError):
            crypto.decrypt(ciphertext, other_tenant, other_connection, other_provider, 1)
    with pytest.raises(ValueError):
        CredentialEncryption({1: secrets.token_bytes(32)}, 1).decrypt(
            ciphertext, tenant, connection, "gemini", 1
        )
    rotated = CredentialEncryption({1: key, 2: secrets.token_bytes(32)}, 2)
    assert rotated.decrypt(ciphertext, tenant, connection, "gemini", 1) == plaintext
    new_ciphertext = rotated.encrypt(plaintext, tenant, connection, "gemini")
    assert rotated.decrypt(new_ciphertext, tenant, connection, "gemini", 2) == plaintext


@pytest.mark.parametrize(
    "keyring",
    [None, "not-json", '{"1":"bad-key"}', '{"2":"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="}'],
)
def test_invalid_startup_keyring(keyring: str | None) -> None:
    with pytest.raises(ValidationError):
        Settings(
            app_env="dev",
            byok_enabled=True,
            byok_encryption_keys=SecretStr(keyring) if keyring else None,
        )
