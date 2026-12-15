from datetime import UTC, datetime
from decimal import Decimal
from typing import Generic, Literal, TypeVar
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class TenantCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    slug: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
    allowed_models: list[str] | None = None


class TenantPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    status: Literal["active", "suspended"] | None = None
    allowed_models: list[str] | None = None

    @model_validator(mode="after")
    def nonnull_fields(self) -> "TenantPatch":
        if any(
            field in self.model_fields_set and getattr(self, field) is None
            for field in ("name", "status")
        ):
            raise ValueError("name and status cannot be null")
        return self


class TenantView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    name: str
    slug: str
    status: Literal["active", "suspended"]
    is_demo: bool = False
    allowed_models: list[str] | None
    created_at: datetime
    updated_at: datetime
    cache_mode: Literal["off", "exact", "semantic", "semantic_shadow"] = "off"
    cache_scope: Literal["tenant", "user"] = "tenant"
    cache_ttl_seconds: int | None = None
    freshness_policy: Literal["strict", "standard", "off"] = "standard"
    cache_max_ttl_seconds: int | None = None
    allow_self_service_invalidation: bool = True
    similarity_threshold: Decimal | None = None
    routing_mode: Literal["off", "shadow", "on"] = "off"
    routing_policy: Literal["cost", "balanced", "quality"] = "balanced"
    routing_default_tier: Literal["small", "medium", "powerful"] = "powerful"
    routing_engine: Literal["rules", "ml"] = "rules"


class TenantCachePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["off", "exact", "semantic", "semantic_shadow"] | None = None
    freshness_policy: Literal["strict", "standard", "off"] | None = None
    cache_max_ttl_seconds: int | None = Field(default=None, ge=1, le=31536000)
    allow_self_service_invalidation: bool | None = None
    force: bool = False
    scope: Literal["tenant", "user"] | None = None
    ttl: int | None = Field(default=None, ge=1, le=31536000)
    threshold: Decimal | None = Field(default=None, ge=Decimal("0.5"), le=Decimal("1"))

    @model_validator(mode="after")
    def nonnull(self) -> "TenantCachePatch":
        if any(
            f in self.model_fields_set and getattr(self, f) is None
            for f in ("mode", "scope", "freshness_policy", "allow_self_service_invalidation")
        ):
            raise ValueError(
                "mode, scope, freshness_policy and allow_self_service_invalidation cannot be null"
            )
        return self


class KeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="default", min_length=1, max_length=200)
    expires_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def future_expiry(self) -> "KeyCreate":
        if self.expires_at is not None and self.expires_at <= datetime.now(UTC):
            raise ValueError("expires_at must be in the future")
        return self


class KeyView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    tenant_id: UUID
    name: str
    key_prefix: str
    status: Literal["active", "revoked"]
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    expires_at: datetime | None


class KeyCreated(KeyView):
    key: str


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    data: list[T]
    total: int
    offset: int
    limit: int


class UsageView(BaseModel):
    group: str | None
    requests: int
    success_count: int
    error_count: int
    rate_limited_count: int = 0
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    total_cost: Decimal
    fallback_rate: Decimal
    avg_attempts: Decimal
    avg_latency_ms: Decimal
    p95_latency_ms: Decimal
    cache_hit_rate: Decimal = Decimal(0)
    saved_cost: Decimal = Decimal(0)


class AttemptView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    request_log_id: UUID
    attempt_number: int
    provider: str
    upstream_model: str
    deployment_id: str | None
    status: Literal["success", "error"]
    error_type: str | None
    http_status: int | None
    latency_ms: Decimal
    backoff_ms_before: Decimal | None
    created_at: datetime
