from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.db.models import AdminSession
from app.services.admin_auth import Principal

router = APIRouter(prefix="/auth/admin", tags=["Admin authentication"])


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=1024, repr=False)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=1024, repr=False)
    new_password: str = Field(min_length=12, max_length=1024, repr=False)


class SessionToken(BaseModel):
    token: str
    token_type: str = "Bearer"


class Identity(BaseModel):
    id: UUID
    username: str


class Result(BaseModel):
    success: bool = True


class SessionView(BaseModel):
    id: UUID
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    ip: str | None
    user_agent: str | None
    current: bool


async def session_user(request: Request) -> Principal:
    parts = request.headers.get("Authorization", "").split()
    token = parts[1] if len(parts) == 2 and parts[0].lower() == "bearer" else ""
    principal: Principal = await request.app.state.admin_auth.authenticate(token)
    request.state.admin_actor = principal.username
    request.state.admin_actor_type = "session"
    return principal


User = Annotated[Principal, Depends(session_user)]


@router.post("/login")
async def login(data: Login, request: Request) -> SessionToken:
    token = await request.app.state.admin_auth.login(
        data.username,
        data.password,
        request.client.host if request.client else "unknown",
        request.headers.get("User-Agent", ""),
    )
    return SessionToken(token=token)


@router.get("/me")
async def me(user: User) -> Identity:
    return Identity(id=user.user_id, username=user.username)


@router.post("/logout")
async def logout(request: Request, user: User) -> Result:
    await request.app.state.admin_auth.revoke(user, user.session_id)
    return Result()


@router.post("/change-password")
async def change_password(data: PasswordChange, request: Request, user: User) -> Result:
    await request.app.state.admin_auth.change_password(
        user, data.current_password, data.new_password
    )
    return Result()


@router.get("/sessions")
async def sessions(request: Request, user: User) -> list[SessionView]:
    async with request.app.state.database.sessions() as db:
        rows = await db.scalars(
            select(AdminSession)
            .where(AdminSession.user_id == user.user_id)
            .order_by(AdminSession.created_at.desc())
            .limit(100)
        )
        return [
            SessionView(
                id=row.id,
                created_at=row.created_at,
                last_used_at=row.last_used_at,
                expires_at=row.expires_at,
                revoked_at=row.revoked_at,
                ip=row.ip,
                user_agent=row.user_agent,
                current=row.id == user.session_id,
            )
            for row in rows
        ]


@router.delete("/sessions/{session_id}")
async def revoke_session(session_id: UUID, request: Request, user: User) -> Result:
    return Result(success=await request.app.state.admin_auth.revoke(user, session_id))
