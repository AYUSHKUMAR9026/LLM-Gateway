"""Dashboard authentication; all password work runs outside the event loop."""

import asyncio
import hashlib
import secrets
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import select, update

from app.core.config import Settings
from app.core.errors import GatewayError
from app.db.models import AdminSession, AdminUser
from app.db.session import SessionFactory
from app.services.limit_scripts import JUDGE_RATE
from app.services.redis_runtime import RedisRuntime

HASHER = PasswordHasher()
# A valid hash makes unknown usernames do the same expensive work as known users.
DUMMY_HASH = HASHER.hash(secrets.token_urlsafe(32))


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def verify(password: str, encoded: str) -> bool:
    try:
        return HASHER.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False


def denied() -> GatewayError:
    return GatewayError(
        401, "Invalid credentials or session.", "invalid_admin_token", "authentication_error"
    )


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    username: str
    session_id: UUID


class AdminAuth:
    def __init__(self, sessions: SessionFactory, settings: Settings, redis: RedisRuntime) -> None:
        self.sessions = sessions
        self.settings = settings
        self.redis = redis

    async def create(self, username: str, password: str) -> AdminUser:
        username = username.strip().lower()
        if not username or len(username) > 100 or len(password) < 12 or len(password) > 1024:
            raise GatewayError(
                400,
                "Username must be 1–100 characters; password must be 12–1024 characters.",
                "invalid_admin",
            )
        encoded = await asyncio.to_thread(HASHER.hash, password)
        async with self.sessions.begin() as db:
            user = AdminUser(username=username, password_hash=encoded)
            db.add(user)
        return user

    async def login(self, username: str, password: str, ip: str, agent: str) -> str:
        username = username.strip().lower()
        for scope, value, maximum in (
            ("ip", ip, self.settings.admin_login_per_ip),
            ("username", username, self.settings.admin_login_per_username),
        ):
            key = self.settings.redis_prefix + ":admin-login:" + scope + ":" + digest(value)

            async def increment(key: str = key, maximum: int = maximum) -> int:
                return await cast(
                    Awaitable[int],
                    self.redis.client.eval(
                        JUDGE_RATE,
                        1,
                        key,
                        str(maximum),
                        secrets.token_hex(16),
                    ),
                )

            count = await self.redis.call(increment)
            if count is not None and int(count) == 0:
                raise denied()
        # Do not hold row locks or DB connections during Argon2 work.
        async with self.sessions() as db:
            user = await db.scalar(select(AdminUser).where(AdminUser.username == username))
            encoded = user.password_hash if user else DUMMY_HASH
        valid = await asyncio.to_thread(verify, password, encoded)
        now = datetime.now(UTC)
        token = secrets.token_urlsafe(32)
        accepted = False
        if user is not None:
            async with self.sessions.begin() as db:
                current = await db.scalar(
                    select(AdminUser).where(AdminUser.id == user.id).with_for_update()
                )
                if current is not None:
                    accepted = (
                        valid
                        and current.password_hash == encoded
                        and current.status == "active"
                        and (current.locked_until is None or current.locked_until <= now)
                    )
                    if accepted:
                        current.failed_attempts = 0
                        current.locked_until = None
                        current.last_login_at = now
                        db.add(
                            AdminSession(
                                user_id=current.id,
                                token_hash=digest(token),
                                expires_at=now
                                + timedelta(seconds=self.settings.admin_session_lifetime_seconds),
                                last_used_at=now,
                                ip=ip[:64],
                                user_agent=agent[:512],
                            )
                        )
                    else:
                        current.failed_attempts = min(30, current.failed_attempts + 1)
                        if current.failed_attempts >= 5:
                            current.locked_until = now + timedelta(
                                seconds=min(900, 2 ** (current.failed_attempts - 5))
                            )
        if not accepted:
            raise denied()
        return token

    async def authenticate(self, token: str) -> Principal:
        now = datetime.now(UTC)
        async with self.sessions.begin() as db:
            row = (
                await db.execute(
                    select(AdminSession, AdminUser)
                    .join(AdminUser)
                    .where(
                        AdminSession.token_hash == digest(token),
                        AdminSession.revoked_at.is_(None),
                        AdminSession.expires_at > now,
                        AdminSession.last_used_at
                        > now - timedelta(seconds=self.settings.admin_session_idle_seconds),
                        AdminUser.status == "active",
                    )
                    .with_for_update(of=AdminSession)
                )
            ).first()
            if row is None:
                raise denied()
            session, user = row
            session.last_used_at = now
            return Principal(user.id, user.username, session.id)

    async def revoke(self, principal: Principal, session_id: UUID) -> bool:
        async with self.sessions.begin() as db:
            result = await db.execute(
                update(AdminSession)
                .where(
                    AdminSession.id == session_id,
                    AdminSession.user_id == principal.user_id,
                )
                .values(revoked_at=datetime.now(UTC))
                .returning(AdminSession.id)
            )
            return result.scalar_one_or_none() is not None

    async def change_password(self, principal: Principal, old: str, new: str) -> None:
        if len(new) < 12 or len(new) > 1024:
            raise GatewayError(400, "Password must be 12–1024 characters.", "invalid_password")
        async with self.sessions() as db:
            user = await db.get(AdminUser, principal.user_id)
        if user is None or not await asyncio.to_thread(verify, old, user.password_hash):
            raise denied()
        encoded = await asyncio.to_thread(HASHER.hash, new)
        async with self.sessions.begin() as db:
            current = await db.scalar(
                select(AdminUser).where(AdminUser.id == user.id).with_for_update()
            )
            if current is None or current.password_hash != user.password_hash:
                raise denied()
            current.password_hash = encoded
            await db.execute(
                update(AdminSession)
                .where(AdminSession.user_id == user.id)
                .values(revoked_at=datetime.now(UTC))
            )
