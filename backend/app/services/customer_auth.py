"""Customer credentials, workspace provisioning and session lifecycle."""

import asyncio
import logging
import secrets
import smtplib
import ssl
from collections.abc import Awaitable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings
from app.core.errors import GatewayError
from app.db.models import (
    AdminAuditLog,
    CustomerActionToken,
    CustomerSession,
    CustomerUser,
    Tenant,
    TenantMembership,
)
from app.db.session import SessionFactory
from app.services.admin_auth import DUMMY_HASH, HASHER, digest, verify
from app.services.limit_scripts import JUDGE_RATE
from app.services.redis_runtime import RedisRuntime


def denied() -> GatewayError:
    return GatewayError(401, "Invalid credentials or session.", "invalid_customer_session")


@dataclass(frozen=True)
class CustomerPrincipal:
    user_id: UUID
    tenant_id: UUID
    session_id: UUID
    email: str
    full_name: str
    workspace_name: str


class CustomerAuth:
    def __init__(self, sessions: SessionFactory, settings: Settings, redis: RedisRuntime) -> None:
        self.sessions = sessions
        self.settings = settings
        self.redis = redis

    async def throttle(self, action: str, email: str, ip: str) -> None:
        scopes = [("ip", ip, 20)]
        if email:
            scopes.append(("email", email, 5))
        for scope, value, maximum in scopes:
            key = f"{self.settings.redis_prefix}:customer:{action}:{scope}:{digest(value)}"

            async def increment(key: str = key, maximum: int = maximum) -> int:
                return await cast(
                    Awaitable[int],
                    self.redis.client.eval(JUDGE_RATE, 1, key, str(maximum), secrets.token_hex(16)),
                )

            result = await self.redis.call(increment)
            if result is None:
                raise GatewayError(
                    503, "Authentication temporarily unavailable.", "auth_unavailable"
                )
            if not result:
                raise GatewayError(
                    429, "Too many attempts. Try again later.", "customer_rate_limit"
                )

    def deliver(self, email: str, purpose: str, token: str) -> None:
        message = EmailMessage()
        message["From"] = self.settings.customer_email_sender
        message["To"] = email
        message["Subject"] = (
            "LLM Gateway account verification"
            if purpose == "verify_email"
            else "LLM Gateway password reset"
        )
        message.set_content(f"Your single-use token is {token}")
        directory = self.settings.customer_email_directory
        if directory is not None and self.settings.app_env != "production":
            directory.mkdir(parents=True, exist_ok=True)
            with (directory / f"{uuid4().hex}.eml").open("x", encoding="utf-8") as file:
                file.write(message.as_string())
            return
        if not self.settings.customer_smtp_host:
            raise GatewayError(503, "Email delivery temporarily unavailable.", "email_unavailable")
        try:
            with smtplib.SMTP(
                self.settings.customer_smtp_host, self.settings.customer_smtp_port, timeout=10
            ) as smtp:
                smtp.starttls(context=ssl.create_default_context())
                if self.settings.customer_smtp_username and self.settings.customer_smtp_password:
                    smtp.login(
                        self.settings.customer_smtp_username,
                        self.settings.customer_smtp_password.get_secret_value(),
                    )
                smtp.send_message(message)
        except (OSError, smtplib.SMTPException):
            raise GatewayError(
                503, "Email delivery temporarily unavailable.", "email_unavailable"
            ) from None

    async def register(self, email: str, password: str, name: str, workspace: str) -> None:
        if not self.settings.customer_registration_enabled:
            raise GatewayError(403, "Registration is disabled.", "registration_disabled")
        encoded = await asyncio.to_thread(HASHER.hash, password)
        token = secrets.token_urlsafe(32)
        user_id, tenant_id = uuid4(), uuid4()
        try:
            async with self.sessions.begin() as db:
                db.add(CustomerUser(id=user_id, email=email, password_hash=encoded, full_name=name))
                db.add(
                    Tenant(
                        id=tenant_id,
                        name=workspace,
                        slug=f"workspace-{tenant_id.hex}",
                        credential_mode="byok",
                        cache_mode="exact",
                        is_demo=self.settings.byok_mock_enabled,
                        allowed_models=[],
                        rpm_limit=min(10, self.settings.byok_max_rpm),
                        tpm_limit=min(10000, self.settings.byok_max_tpm),
                    )
                )
                await db.flush()
                db.add(TenantMembership(user_id=user_id, tenant_id=tenant_id))
                db.add(
                    CustomerActionToken(
                        user_id=user_id,
                        token_hash=digest(token),
                        purpose="verify_email",
                        expires_at=datetime.now(UTC) + timedelta(hours=24),
                    )
                )
                db.add(
                    AdminAuditLog(
                        actor=str(user_id),
                        actor_type="customer",
                        action="customer.register",
                        target_type="workspace",
                        target_id=str(tenant_id),
                        tenant_id=tenant_id,
                        request_id="registration",
                        outcome="success",
                    )
                )
        except IntegrityError:
            return
        await self.send_action(email, "verify_email", token)

    async def send_action(self, email: str, purpose: str, token: str) -> None:
        try:
            await asyncio.to_thread(self.deliver, email, purpose, token)
        except (GatewayError, OSError, ValueError):
            # Keep the public response uniform; accounts still require verification.
            logging.getLogger("gateway").warning("customer_email_delivery_failed")

    async def login(self, email: str, password: str) -> str:
        async with self.sessions() as db:
            user = await db.scalar(select(CustomerUser).where(CustomerUser.email == email))
        encoded = user.password_hash if user else DUMMY_HASH
        if not await asyncio.to_thread(verify, password, encoded) or user is None:
            raise denied()
        token = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        async with self.sessions.begin() as db:
            current = await db.get(CustomerUser, user.id, with_for_update=True)
            if (
                current is None
                or current.status != "active"
                or current.email_verified_at is None
                or current.password_hash != encoded
            ):
                raise denied()
            workspace = await db.scalar(
                select(Tenant.id)
                .join(TenantMembership, TenantMembership.tenant_id == Tenant.id)
                .where(
                    TenantMembership.user_id == user.id,
                    Tenant.status == "active",
                    Tenant.credential_mode == "byok",
                    TenantMembership.role == "owner",
                )
            )
            if workspace is None:
                raise denied()
            db.add(
                CustomerSession(
                    user_id=user.id,
                    token_hash=digest(token),
                    expires_at=now + timedelta(seconds=self.settings.customer_session_seconds),
                )
            )
        return token

    async def authenticate(self, token: str) -> CustomerPrincipal:
        async with self.sessions.begin() as db:
            row = (
                await db.execute(
                    select(CustomerSession, CustomerUser, TenantMembership, Tenant)
                    .join(CustomerUser, CustomerSession.user_id == CustomerUser.id)
                    .join(TenantMembership, TenantMembership.user_id == CustomerUser.id)
                    .join(Tenant, Tenant.id == TenantMembership.tenant_id)
                    .where(
                        CustomerSession.token_hash == digest(token),
                        CustomerSession.revoked_at.is_(None),
                        CustomerSession.expires_at > datetime.now(UTC),
                        CustomerUser.status == "active",
                        CustomerUser.email_verified_at.is_not(None),
                        TenantMembership.role == "owner",
                        Tenant.status == "active",
                        Tenant.credential_mode == "byok",
                    )
                    .with_for_update(of=CustomerSession)
                )
            ).one_or_none()
            if row is None:
                raise denied()
            session, user, membership, tenant = row
            session.last_used_at = datetime.now(UTC)
            return CustomerPrincipal(
                user.id, membership.tenant_id, session.id, user.email, user.full_name, tenant.name
            )

    async def revoke(self, principal: CustomerPrincipal, session_id: UUID) -> None:
        async with self.sessions.begin() as db:
            await db.execute(
                update(CustomerSession)
                .where(
                    CustomerSession.user_id == principal.user_id,
                    CustomerSession.id == session_id,
                )
                .values(revoked_at=datetime.now(UTC))
            )

    async def issue_action(self, email: str, purpose: str) -> None:
        token = secrets.token_urlsafe(32)
        async with self.sessions.begin() as db:
            user = await db.scalar(
                select(CustomerUser)
                .where(CustomerUser.email == email, CustomerUser.status == "active")
                .with_for_update()
            )
            if user is None or (purpose == "verify_email" and user.email_verified_at is not None):
                return
            now = datetime.now(UTC)
            await db.execute(
                update(CustomerActionToken)
                .where(
                    CustomerActionToken.user_id == user.id,
                    CustomerActionToken.purpose == purpose,
                    CustomerActionToken.used_at.is_(None),
                )
                .values(used_at=now)
            )
            db.add(
                CustomerActionToken(
                    user_id=user.id,
                    token_hash=digest(token),
                    purpose=purpose,
                    expires_at=now + timedelta(minutes=30),
                )
            )
        await self.send_action(email, purpose, token)

    async def consume_action(self, token: str, purpose: str, password: str | None = None) -> None:
        encoded = await asyncio.to_thread(HASHER.hash, password) if password is not None else None
        now = datetime.now(UTC)
        async with self.sessions.begin() as db:
            user_id = await db.scalar(
                select(CustomerActionToken.user_id).where(
                    CustomerActionToken.token_hash == digest(token),
                    CustomerActionToken.purpose == purpose,
                )
            )
            if user_id is None:
                raise denied()
            user = await db.get(CustomerUser, user_id, with_for_update=True)
            if user is None or user.status != "active":
                raise denied()
            result = await db.execute(
                update(CustomerActionToken)
                .where(
                    CustomerActionToken.token_hash == digest(token),
                    CustomerActionToken.purpose == purpose,
                    CustomerActionToken.expires_at > datetime.now(UTC),
                    CustomerActionToken.used_at.is_(None),
                )
                .values(used_at=now)
                .returning(CustomerActionToken.id)
            )
            if result.scalar_one_or_none() is None:
                raise denied()
            if purpose == "verify_email":
                user.email_verified_at = now
            elif encoded is not None:
                user.password_hash = encoded
                await db.execute(
                    update(CustomerSession)
                    .where(CustomerSession.user_id == user.id)
                    .values(revoked_at=now)
                )

    async def change_password(self, principal: CustomerPrincipal, old: str, new: str) -> None:
        async with self.sessions() as db:
            user = await db.get(CustomerUser, principal.user_id)
        if user is None or not await asyncio.to_thread(verify, old, user.password_hash):
            raise denied()
        encoded = await asyncio.to_thread(HASHER.hash, new)
        async with self.sessions.begin() as db:
            current = await db.get(CustomerUser, principal.user_id, with_for_update=True)
            if current is None or current.password_hash != user.password_hash:
                raise denied()
            current.password_hash = encoded
            await db.execute(
                update(CustomerActionToken)
                .where(
                    CustomerActionToken.user_id == user.id,
                    CustomerActionToken.purpose == "reset_password",
                    CustomerActionToken.used_at.is_(None),
                )
                .values(used_at=datetime.now(UTC))
            )
            await db.execute(
                update(CustomerSession)
                .where(CustomerSession.user_id == user.id)
                .values(revoked_at=datetime.now(UTC))
            )
