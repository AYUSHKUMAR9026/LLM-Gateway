from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.schemas.chat import ChatRequest


class Invalidation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Literal["tenant", "model", "tag", "request", "global"]
    model: str | None = None
    tag: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._:-]{1,64}$")
    request: ChatRequest | None = None
    scope_user_id: str | None = None
    reason: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def target(self) -> "Invalidation":
        if (self.scope == "model") != (self.model is not None):
            raise ValueError("Only model scope requires model")
        if (self.scope == "tag") != (self.tag is not None):
            raise ValueError("Only tag scope requires tag")
        if (self.scope == "request") != (self.request is not None):
            raise ValueError("Only request scope requires request")
        if self.scope_user_id is not None and self.scope != "request":
            raise ValueError("Only request scope accepts scope_user_id")
        return self


class AdminInvalidation(Invalidation):
    tenant_id: UUID | None = None

    @model_validator(mode="after")
    def owner(self) -> "AdminInvalidation":
        if (self.scope == "global") != (self.tenant_id is None):
            raise ValueError("Only global scope omits tenant_id")
        return self


class CachePurge(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: UUID
    older_than: AwareDatetime
    model: str | None = None
    limit: int = Field(default=1000, ge=1, le=10000)
