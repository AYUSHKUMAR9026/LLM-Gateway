import hashlib
import hmac
import re
import secrets

KEY_PATTERN = re.compile(r"^lgw_([A-Za-z0-9]{8})_([A-Za-z0-9_-]{32,})$", re.ASCII)


def generate_key() -> tuple[str, str]:
    prefix = "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(8))
    return prefix, f"lgw_{prefix}_{secrets.token_urlsafe(32)}"


def key_prefix(raw: str) -> str | None:
    match = KEY_PATTERN.fullmatch(raw)
    return match[1] if match else None


def hash_key(raw: str, secret: str) -> str:
    return hmac.new(secret.encode(), raw.encode(), hashlib.sha256).hexdigest()


def verify_key(raw: str, expected: str, secret: str) -> bool:
    return hmac.compare_digest(hash_key(raw, secret), expected)
