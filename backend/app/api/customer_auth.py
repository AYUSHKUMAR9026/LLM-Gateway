from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import select

from app.core.errors import GatewayError
from app.db.models import CustomerSession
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
