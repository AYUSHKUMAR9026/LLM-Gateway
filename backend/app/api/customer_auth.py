import asyncio
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import delete, select, update

from app.core.errors import GatewayError
from app.db.models import (
    AdminAuditLog,
    APIKey,
    CustomerSession,
    CustomerUser,
    ProviderConnection,
    Tenant,
)
from app.services.admin_auth import verify
from app.services.customer_auth import CustomerAuth, CustomerPrincipal

router = APIRouter(prefix="/auth/customer", tags=["Customer authentication"])
COOKIE = "gateway_customer_session"


class EmailInput(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")

    @field_validator("email", mode="before")
    @classmethod
    def normalize(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value


class Registration(EmailInput):
    full_name: str = Field(min_length=1, max_length=200)
    workspace_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=12, max_length=1024, repr=False)
    confirm_password: str = Field(min_length=12, max_length=1024, repr=False)

    @field_validator("full_name", "workspace_name")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Name is required")
        return value.strip()

    @model_validator(mode="after")
    def matching(self) -> "Registration":
        if self.password != self.confirm_password:
            raise ValueError("Passwords must match")
        return self


class Login(EmailInput):
    password: str = Field(min_length=1, max_length=1024, repr=False)


class ActionToken(BaseModel):
    token: str = Field(min_length=32, max_length=128, repr=False)


class Reset(ActionToken):
    password: str = Field(min_length=12, max_length=1024, repr=False)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024, repr=False)
    new_password: str = Field(min_length=12, max_length=1024, repr=False)


class Result(BaseModel):
    success: bool = True


class SessionView(BaseModel):
    id: UUID
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    current: bool


class ProfileChange(BaseModel):
    full_name: str = Field(min_length=1, max_length=200)
    workspace_name: str = Field(min_length=1, max_length=200)


class DeletionRequest(BaseModel):
    password: str = Field(min_length=1, max_length=1024, repr=False)
    confirmation: str = Field(pattern="^DELETE MY WORKSPACE$")


def service(request: Request) -> CustomerAuth:
    auth: CustomerAuth = request.app.state.customer_auth
    return auth


def trusted_origin(request: Request) -> None:
    if request.headers.get("origin") != request.app.state.settings.customer_origin:
        raise GatewayError(403, "Invalid request origin.", "customer_csrf")


def ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def customer_user(request: Request) -> CustomerPrincipal:
    return await service(request).authenticate(request.cookies.get(COOKIE, ""))


User = Annotated[CustomerPrincipal, Depends(customer_user)]
Mutation = Depends(trusted_origin)


@router.post("/register", dependencies=[Mutation], status_code=202)
async def register(data: Registration, request: Request) -> Result:
    auth = service(request)
    await auth.throttle("register", data.email, ip(request))
    await auth.register(data.email, data.password, data.full_name, data.workspace_name)
    return Result()


@router.post("/login", dependencies=[Mutation])
async def login(data: Login, request: Request, response: Response) -> Result:
    auth = service(request)
    await auth.throttle("login", data.email, ip(request))
    token = await auth.login(data.email, data.password)
    response.set_cookie(
        COOKIE,
        token,
        httponly=True,
        secure=auth.settings.app_env == "production",
        samesite="strict",
        max_age=auth.settings.customer_session_seconds,
    )
    return Result()


@router.get("/me")
async def me(user: User) -> CustomerPrincipal:
    return user


@router.post("/logout", dependencies=[Mutation])
async def logout(request: Request, response: Response, user: User) -> Result:
    await service(request).revoke(user, user.session_id)
    response.delete_cookie(COOKIE)
    return Result()


@router.post("/change-password", dependencies=[Mutation])
async def change_password(data: PasswordChange, request: Request, user: User) -> Result:
    auth = service(request)
    await auth.throttle("change-password", user.email, ip(request))
    await auth.change_password(user, data.current_password, data.new_password)
    return Result()


@router.post("/forgot-password", dependencies=[Mutation], status_code=202)
async def forgot_password(data: EmailInput, request: Request) -> Result:
    auth = service(request)
    await auth.throttle("forgot-password", data.email, ip(request))
    await auth.issue_action(data.email, "reset_password")
    return Result()


@router.post("/resend-verification", dependencies=[Mutation], status_code=202)
async def resend_verification(data: EmailInput, request: Request) -> Result:
    auth = service(request)
    await auth.throttle("resend-verification", data.email, ip(request))
    await auth.issue_action(data.email, "verify_email")
    return Result()


@router.post("/reset-password", dependencies=[Mutation])
async def reset_password(data: Reset, request: Request) -> Result:
    auth = service(request)
    await auth.throttle("reset-password", "", ip(request))
    await auth.consume_action(data.token, "reset_password", data.password)
    return Result()


@router.post("/verify-email", dependencies=[Mutation])
async def verify_email(data: ActionToken, request: Request) -> Result:
    auth = service(request)
    await auth.throttle("verify-email", "", ip(request))
    await auth.consume_action(data.token, "verify_email")
    return Result()


@router.delete("/sessions/{session_id}", dependencies=[Mutation])
async def revoke_session(session_id: UUID, user: User, request: Request) -> Result:
    await service(request).revoke(user, session_id)
    return Result()


@router.get("/sessions")
async def sessions(request: Request, user: User) -> list[SessionView]:
    async with service(request).sessions() as db:
        rows = await db.scalars(
            select(CustomerSession)
            .where(CustomerSession.user_id == user.user_id)
            .order_by(CustomerSession.created_at.desc())
            .limit(100)
        )
        return [
            SessionView(
                id=row.id,
                created_at=row.created_at,
                last_used_at=row.last_used_at,
                expires_at=row.expires_at,
                revoked_at=row.revoked_at,
                current=row.id == user.session_id,
            )
            for row in rows
        ]


@router.patch("/profile", dependencies=[Mutation])
async def profile(data: ProfileChange, user: User, request: Request) -> Result:
    if not data.full_name.strip() or not data.workspace_name.strip():
        raise GatewayError(400, "Names are required.", "invalid_profile")
    async with service(request).sessions.begin() as db:
        customer = await db.get(CustomerUser, user.user_id)
        tenant = await db.get(Tenant, user.tenant_id)
        if customer is None or tenant is None:
            raise GatewayError(404, "Workspace not found.", "workspace_not_found")
        customer.full_name = data.full_name.strip()
        tenant.name = data.workspace_name.strip()
    return Result()


@router.post("/deletion-request", dependencies=[Mutation])
async def deletion_request(data: DeletionRequest, user: User, request: Request) -> Result:
    auth = service(request)
    await auth.throttle("deletion-request", user.email, ip(request))
    async with auth.sessions() as db:
        customer = await db.get(CustomerUser, user.user_id)
    if customer is None or not await asyncio.to_thread(
        verify, data.password, customer.password_hash
    ):
        raise GatewayError(401, "Invalid credentials.", "invalid_customer_session")
    async with auth.sessions.begin() as db:
        current = await db.get(CustomerUser, user.user_id, with_for_update=True)
        tenant = await db.get(Tenant, user.tenant_id, with_for_update=True)
        if current is None or tenant is None or current.password_hash != customer.password_hash:
            raise GatewayError(401, "Invalid credentials.", "invalid_customer_session")
        current.status = "suspended"
        tenant.status = "suspended"
        now = datetime.now(UTC)
        await db.execute(
            update(CustomerSession)
            .where(CustomerSession.user_id == user.user_id)
            .values(revoked_at=now)
        )
        await db.execute(
            update(APIKey)
            .where(APIKey.tenant_id == tenant.id)
            .values(status="revoked", revoked_at=now)
        )
        await db.execute(
            delete(ProviderConnection).where(ProviderConnection.tenant_id == tenant.id)
        )
        db.add(
            AdminAuditLog(
                actor=str(user.user_id),
                actor_type="customer",
                action="customer.deletion_requested",
                target_type="workspace",
                target_id=str(tenant.id),
                tenant_id=tenant.id,
                request_id=request.state.request_id,
                outcome="success",
            )
        )
    return Result()
