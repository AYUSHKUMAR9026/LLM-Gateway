"""Versioned authenticated encryption for tenant-owned provider secrets."""

import base64
import json
import secrets
from typing import TYPE_CHECKING
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import select

from app.db.models import ProviderConnection

if TYPE_CHECKING:
    from app.core.config import Settings
    from app.db.session import SessionFactory


class CredentialEncryption:
    def __init__(self, keys: dict[int, bytes], current: int) -> None:
        if current not in keys or any(len(key) != 32 for key in keys.values()):
            raise ValueError("BYOK requires a current AES-256 encryption key")
        self.keys = keys
        self.current = current

    @classmethod
    def from_settings(cls, settings: "Settings") -> "CredentialEncryption":
        raw = settings.byok_encryption_keys
        try:
            values = json.loads(raw.get_secret_value()) if raw else {}
            keys = {
                int(version): base64.b64decode(key, validate=True)
                for version, key in values.items()
            }
            return cls(keys, settings.byok_key_version)
        except (ValueError, TypeError, AttributeError):
            raise ValueError("Invalid BYOK encryption key configuration") from None

    @staticmethod
    def associated_data(tenant: UUID, connection: UUID, provider: str, version: int) -> bytes:
        return f"gateway-byok:{tenant}:{connection}:{provider}:{version}".encode()

    def encrypt(self, plaintext: str, tenant: UUID, connection: UUID, provider: str) -> str:
        nonce = secrets.token_bytes(12)
        ciphertext = AESGCM(self.keys[self.current]).encrypt(
            nonce,
            plaintext.encode(),
            self.associated_data(tenant, connection, provider, self.current),
        )
        return base64.b64encode(nonce + ciphertext).decode()

    def decrypt(
        self, ciphertext: str, tenant: UUID, connection: UUID, provider: str, version: int
    ) -> str:
        try:
            payload = base64.b64decode(ciphertext, validate=True)
            return (
                AESGCM(self.keys[version])
                .decrypt(
                    payload[:12],
                    payload[12:],
                    self.associated_data(tenant, connection, provider, version),
                )
                .decode()
            )
        except (InvalidTag, KeyError, ValueError):
            raise ValueError("Provider credential cannot be decrypted") from None

    async def rotate_connections(self, sessions: "SessionFactory") -> int:
        """Re-encrypt old versions transactionally, without exposing credentials."""
        count = 0
        async with sessions.begin() as db:
            rows = await db.scalars(
                select(ProviderConnection)
                .where(ProviderConnection.key_version != self.current)
                .order_by(ProviderConnection.id)
                .with_for_update()
            )
            for row in rows:
                plaintext = self.decrypt(
                    row.encrypted_key, row.tenant_id, row.id, row.provider, row.key_version
                )
                row.encrypted_key = self.encrypt(plaintext, row.tenant_id, row.id, row.provider)
                row.key_version = self.current
                row.revision += 1
                count += 1
        return count
