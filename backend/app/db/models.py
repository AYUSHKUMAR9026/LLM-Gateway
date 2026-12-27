import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.db.vector import Vector384


class Base(DeclarativeBase):
    pass


class AdminUser(Base):
    __tablename__ = "admin_users"
    __table_args__ = (CheckConstraint("status IN ('active','disabled')"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    username: Mapped[str] = mapped_column(String(100), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, default="active", server_default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AdminSession(Base):
    __tablename__ = "admin_sessions"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("admin_users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(512))


class AdminAuditLog(Base):
    __tablename__ = "admin_audit_log"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    actor: Mapped[str] = mapped_column(Text)
    actor_type: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(Text)
    target_type: Mapped[str] = mapped_column(Text)
    target_id: Mapped[str | None] = mapped_column(Text)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    reason: Mapped[str | None] = mapped_column(String(500))
    ip: Mapped[str | None] = mapped_column(String(64))
    request_id: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )
    outcome: Mapped[str] = mapped_column(Text)


class UsageRollupHourly(Base):
    __tablename__ = "usage_rollups_hourly"
    hour: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    model_alias: Mapped[str] = mapped_column(Text, primary_key=True)
    resolved_model: Mapped[str] = mapped_column(Text, primary_key=True)
    provider: Mapped[str] = mapped_column(Text, primary_key=True)
    tier: Mapped[str] = mapped_column(Text, primary_key=True)
    route_engine: Mapped[str] = mapped_column(Text, primary_key=True)
    cache_status: Mapped[str] = mapped_column(Text, primary_key=True)
    outcome: Mapped[str] = mapped_column(Text, primary_key=True)
    cascade_outcome: Mapped[str] = mapped_column(Text, primary_key=True)
    requests: Mapped[int] = mapped_column(BigInteger)
    prompt_tokens: Mapped[int] = mapped_column(BigInteger)
    completion_tokens: Mapped[int] = mapped_column(BigInteger)
    cost: Mapped[Decimal] = mapped_column(Numeric(28, 8))
    saved_cost: Mapped[Decimal] = mapped_column(Numeric(28, 8))
    baseline_cost: Mapped[Decimal] = mapped_column(Numeric(28, 8))
    baseline_snapshot_requests: Mapped[int] = mapped_column(BigInteger, server_default="0")
    baseline_estimated_requests: Mapped[int] = mapped_column(BigInteger, server_default="0")
    latency_sum: Mapped[Decimal] = mapped_column(Numeric(28, 3))
    latency_buckets: Mapped[list[int]] = mapped_column(ARRAY(BigInteger))
    error_count: Mapped[int] = mapped_column(BigInteger)
    quality_pass: Mapped[int] = mapped_column(BigInteger)
    quality_evaluated: Mapped[int] = mapped_column(BigInteger)
    cache_eligible: Mapped[int] = mapped_column(BigInteger)
    cache_hits: Mapped[int] = mapped_column(BigInteger)
    escalations: Mapped[int] = mapped_column(BigInteger)


class RollupProcessedLog(Base):
    __tablename__ = "rollup_processed_logs"
    request_log_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)


class RollupDirtyHour(Base):
    __tablename__ = "rollup_dirty_hours"
    hour: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)


class DashboardRollupState(Base):
    __tablename__ = "dashboard_rollup_state"
    __table_args__ = (CheckConstraint("id = 1", name="dashboard_rollup_singleton"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    completed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Tenant(Base):
    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint("credential_mode IN ('operator','byok')", name="tenant_credential_mode"),
        CheckConstraint("cascade_mode IN ('off','shadow','on')", name="tenant_cascade_mode"),
        CheckConstraint(
            "cascade_max_escalations BETWEEN 0 AND 2", name="tenant_cascade_max_escalations"
        ),
        CheckConstraint(
            "on_uncertain IN ('accept','escalate','judge')", name="tenant_on_uncertain"
        ),
        CheckConstraint("judge_mode IN ('off','uncertain','sampled')", name="tenant_judge_mode"),
        CheckConstraint("judge_sample_rate BETWEEN 0 AND 1", name="tenant_judge_sample_rate"),
        CheckConstraint(
            "judge_max_per_minute BETWEEN 0 AND 1000", name="tenant_judge_max_per_minute"
        ),
        CheckConstraint("judge_timeout > 0 AND judge_timeout <= 60", name="tenant_judge_timeout"),
        CheckConstraint(
            "quality_sampling_rate BETWEEN 0 AND 1", name="tenant_quality_sampling_rate"
        ),
        CheckConstraint("routing_mode IN ('off','shadow','on')", name="tenant_routing_mode"),
        CheckConstraint(
            "routing_policy IN ('cost','balanced','quality')", name="tenant_routing_policy"
        ),
        CheckConstraint(
            "routing_default_tier IN ('small','medium','powerful')",
            name="tenant_routing_default_tier",
        ),
        CheckConstraint("routing_engine IN ('rules','ml')", name="tenant_routing_engine"),
        CheckConstraint("status IN ('active','suspended')", name="tenant_status"),
        CheckConstraint(
            "cache_mode IN ('off','exact','semantic','semantic_shadow')", name="tenant_cache_mode"
        ),
        CheckConstraint("cache_scope IN ('tenant','user')", name="tenant_cache_scope"),
        CheckConstraint("cache_ttl_seconds BETWEEN 1 AND 31536000", name="tenant_cache_ttl"),
        CheckConstraint("similarity_threshold BETWEEN 0.5 AND 1.0", name="tenant_cache_threshold"),
        CheckConstraint(
            "freshness_policy IN ('strict','standard','off')", name="tenant_freshness_policy"
        ),
        CheckConstraint(
            "cache_max_ttl_seconds BETWEEN 1 AND 31536000", name="tenant_cache_max_ttl"
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(100), unique=True)
    credential_mode: Mapped[str] = mapped_column(
        Text, default="operator", server_default="operator"
    )
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active")
    is_demo: Mapped[bool] = mapped_column(Boolean, server_default="false")
    allowed_models: Mapped[list[str] | None] = mapped_column(ARRAY(Text), nullable=True)
    byok_default_model: Mapped[str | None] = mapped_column(Text)
    byok_fallback_models: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    byok_policy: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
    routing_mode: Mapped[str] = mapped_column(Text, default="off", server_default="off")
    routing_policy: Mapped[str] = mapped_column(Text, default="balanced", server_default="balanced")
    routing_default_tier: Mapped[str] = mapped_column(
        Text, default="powerful", server_default="powerful"
    )
    routing_engine: Mapped[str] = mapped_column(Text, default="rules", server_default="rules")
    cascade_mode: Mapped[str] = mapped_column(Text, default="off", server_default="off")
    cascade_max_escalations: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    on_uncertain: Mapped[str] = mapped_column(Text, default="accept", server_default="accept")
    judge_mode: Mapped[str] = mapped_column(Text, default="off", server_default="off")
    judge_sample_rate: Mapped[float] = mapped_column(Float, default=0.01, server_default="0.01")
    judge_model: Mapped[str | None] = mapped_column(Text)
    judge_max_per_minute: Mapped[int] = mapped_column(Integer, default=2, server_default="2")
    judge_timeout: Mapped[float] = mapped_column(Float, default=10, server_default="10")
    quality_sampling_rate: Mapped[float] = mapped_column(Float, default=1, server_default="1")
    cascade_adaptive_bypass: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    cache_mode: Mapped[str] = mapped_column(Text, default="off", server_default="off")
    cache_scope: Mapped[str] = mapped_column(Text, default="tenant", server_default="tenant")
    cache_ttl_seconds: Mapped[int | None] = mapped_column(Integer)
    freshness_policy: Mapped[str] = mapped_column(
        Text, default="standard", server_default="standard"
    )
    cache_max_ttl_seconds: Mapped[int | None] = mapped_column(Integer)
    allow_self_service_invalidation: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )
    similarity_threshold: Mapped[Decimal | None] = mapped_column(Numeric(8, 6))
    rpm_limit: Mapped[int | None] = mapped_column(BigInteger)
    tpm_limit: Mapped[int | None] = mapped_column(BigInteger)
    monthly_budget: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    budget_enforcement: Mapped[str] = mapped_column(Text, default="soft", server_default="soft")
    budget_warn_thresholds: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), default=lambda: [80, 95], server_default="{80,95}"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class CustomerUser(Base):
    __tablename__ = "customer_users"
    __table_args__ = (CheckConstraint("status IN ('active','suspended')"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    password_hash: Mapped[str] = mapped_column(Text)
    full_name: Mapped[str] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(Text, default="active", server_default="active")
    email_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class TenantMembership(Base):
    __tablename__ = "tenant_memberships"
    __table_args__ = (UniqueConstraint("user_id", "tenant_id"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customer_users.id", ondelete="CASCADE"), index=True
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    role: Mapped[str] = mapped_column(Text, default="owner", server_default="owner")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CustomerSession(Base):
    __tablename__ = "customer_sessions"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customer_users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CustomerActionToken(Base):
    __tablename__ = "customer_action_tokens"
    __table_args__ = (CheckConstraint("purpose IN ('verify_email','reset_password')"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customer_users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    purpose: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProviderConnection(Base):
    __tablename__ = "provider_connections"
    __table_args__ = (
        CheckConstraint("provider IN ('openai','gemini','groq')"),
        CheckConstraint("status IN ('unverified','verified','failed','mock_verified')"),
        UniqueConstraint("tenant_id", "display_name"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    provider: Mapped[str] = mapped_column(Text)
    display_name: Mapped[str] = mapped_column(String(100))
    encrypted_key: Mapped[str] = mapped_column(Text)
    masked_key: Mapped[str] = mapped_column(String(20))
    key_version: Mapped[int] = mapped_column(Integer)
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    status: Mapped[str] = mapped_column(Text, default="unverified", server_default="unverified")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    platform_disabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    discovered_models: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default="{}")
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verification_error: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class APIKey(Base):
    __tablename__ = "api_keys"
    __table_args__ = (CheckConstraint("status IN ('active','revoked')", name="key_status"),)
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    name: Mapped[str] = mapped_column(String(200))
    is_internal: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    key_prefix: Mapped[str] = mapped_column(String(8), unique=True, index=True)
    key_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="active", server_default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rpm_limit: Mapped[int | None] = mapped_column(BigInteger)
    tpm_limit: Mapped[int | None] = mapped_column(BigInteger)


class BudgetEvent(Base):
    __tablename__ = "budget_events"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "period_start",
            "kind",
            "threshold_percent",
            name="uq_budget_event",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "kind IN ('warning','exceeded','hard_block_started','reset','reconciled_adjustment')",
            name="budget_event_kind",
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(Text)
    threshold_percent: Mapped[int | None] = mapped_column(Integer)
    spend_at_event: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    budget_at_event: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RequestLog(Base):
    __tablename__ = "request_logs"
    __table_args__ = (
        CheckConstraint("status IN ('success','error')", name="log_status"),
        Index("ix_logs_tenant_created", "tenant_id", "created_at"),
        Index("ix_logs_tenant_model_created", "tenant_id", "resolved_model", "created_at"),
        Index("ix_logs_key_created", "api_key_id", "created_at"),
        Index("ix_logs_created_id", "created_at", "id"),
        Index("ix_logs_tenant_created_id", "tenant_id", "created_at", "id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"))
    api_key_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("api_keys.id"))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    fallback_used: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    requested_model: Mapped[str] = mapped_column(Text)
    routed_tier: Mapped[str | None] = mapped_column(Text)
    routed_model: Mapped[str | None] = mapped_column(Text)
    route_policy: Mapped[str | None] = mapped_column(Text)
    route_engine: Mapped[str | None] = mapped_column(Text)
    router_version: Mapped[str | None] = mapped_column(Text)
    route_confidence: Mapped[float | None] = mapped_column(Numeric(18, 8))
    route_reasons: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    route_overridden_by: Mapped[str | None] = mapped_column(Text)
    route_latency_us: Mapped[int | None] = mapped_column(BigInteger)
    route_mode: Mapped[str | None] = mapped_column(Text)
    shadow_tier: Mapped[str | None] = mapped_column(Text)
    cascade_mode: Mapped[str | None] = mapped_column(Text)
    cascade_outcome: Mapped[str | None] = mapped_column(Text)
    cascade_steps: Mapped[int | None] = mapped_column(Integer)
    escalated_from_tier: Mapped[str | None] = mapped_column(Text)
    final_tier: Mapped[str | None] = mapped_column(Text)
    quality_verdict: Mapped[str | None] = mapped_column(Text)
    quality_score: Mapped[float | None] = mapped_column(Float)
    quality_failed_checks: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    quality_source: Mapped[str | None] = mapped_column(Text)
    judge_used: Mapped[bool | None] = mapped_column(Boolean)
    judge_score: Mapped[int | None] = mapped_column(Integer)
    evaluation_latency_us: Mapped[int | None] = mapped_column(BigInteger)
    cost_final_step: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    cost_cascade_overhead: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    resolved_model: Mapped[str | None] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(Text)
    deployment_id: Mapped[str | None] = mapped_column(Text)
    upstream_model: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20))
    error_type: Mapped[str | None] = mapped_column(Text)
    http_status: Mapped[int] = mapped_column(Integer)
    prompt_tokens: Mapped[int] = mapped_column(BigInteger)
    completion_tokens: Mapped[int] = mapped_column(BigInteger)
    total_tokens: Mapped[int] = mapped_column(BigInteger)
    usage_estimated: Mapped[bool] = mapped_column(Boolean)
    input_price_per_million: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    output_price_per_million: Mapped[Decimal] = mapped_column(Numeric(24, 12))
    cost: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    baseline_cost: Mapped[Decimal | None] = mapped_column(Numeric(28, 8))
    baseline_snapshotted: Mapped[bool] = mapped_column(Boolean, server_default="false")
    latency_ms: Mapped[Decimal] = mapped_column(Numeric(18, 3))
    time_to_first_token_ms: Mapped[Decimal | None] = mapped_column(Numeric(18, 3))
    stream: Mapped[bool] = mapped_column(Boolean)
    cache_status: Mapped[str | None] = mapped_column(Text)
    cache_similarity: Mapped[Decimal | None] = mapped_column(Numeric(10, 8))
    cache_entry_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    cache_skip_reason: Mapped[str | None] = mapped_column(Text)
    execution_diagnostics: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    cache_lookup_reason: Mapped[str | None] = mapped_column(Text)
    cache_write_status: Mapped[str | None] = mapped_column(Text)
    shadow_outcome: Mapped[str | None] = mapped_column(Text)
    shadow_entry_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    shadow_saved_cost: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    saved_cost: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    saved_tokens: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    request_body: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    response_body: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))


class RequestAttempt(Base):
    __tablename__ = "request_attempts"
    __table_args__ = (
        CheckConstraint("status IN ('success','error')", name="attempt_status"),
        Index("ix_attempts_request_log", "request_log_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    request_log_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("request_logs.id"))
    attempt_number: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(Text)
    deployment_id: Mapped[str | None] = mapped_column(Text)
    upstream_model: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20))
    error_type: Mapped[str | None] = mapped_column(Text)
    http_status: Mapped[int | None] = mapped_column(Integer)
    latency_ms: Mapped[Decimal] = mapped_column(Numeric(18, 3))
    backoff_ms_before: Mapped[Decimal | None] = mapped_column(Numeric(18, 3))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class RequestCascadeStep(Base):
    __tablename__ = "request_cascade_steps"
    __table_args__ = (
        CheckConstraint(
            "decision IN ('accept','escalate','blocked','skipped','final')",
            name="cascade_step_decision",
        ),
    )
    request_log_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("request_logs.id"), primary_key=True
    )
    step_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    tier: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(Text)
    deployment: Mapped[str | None] = mapped_column(Text)
    tokens: Mapped[int] = mapped_column(BigInteger)
    prompt_tokens: Mapped[int] = mapped_column(BigInteger)
    completion_tokens: Mapped[int] = mapped_column(BigInteger)
    cost: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    latency_ms: Mapped[float] = mapped_column(Float)
    verdict: Mapped[str] = mapped_column(Text)
    score: Mapped[float] = mapped_column(Float)
    failed_checks: Mapped[list[str]] = mapped_column(ARRAY(Text))
    decision: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)


class JudgeCall(Base):
    __tablename__ = "judge_calls"
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    request_log_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("request_logs.id"), index=True)
    judge_model: Mapped[str] = mapped_column(Text)
    tokens: Mapped[int] = mapped_column(BigInteger)
    cost: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    latency_ms: Mapped[float] = mapped_column(Float)
    verdict: Mapped[str | None] = mapped_column(Text)
    deterministic_verdict: Mapped[str | None] = mapped_column(Text)
    score: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text)


class CacheEntry(Base):
    __tablename__ = "cache_entries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "scope_key", "request_hash", name="uq_cache_request"),
        CheckConstraint("embedding_dimension = 384", name="cache_dimension"),
        Index("ix_cache_context", "tenant_id", "model_alias", "context_fingerprint"),
        Index("ix_cache_expiry", "expires_at"),
        Index(
            "ix_cache_equivalence",
            "tenant_id",
            "scope_key",
            "model_alias",
            "context_fingerprint",
            "equivalence_key",
        ),
        Index(
            "ix_cache_generations",
            "tenant_id",
            "model_alias",
            "generation_global",
            "generation_tenant",
            "generation_model",
            "cache_version",
        ),
        Index(
            "ix_cache_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "public.vector_cosine_ops"},
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id", ondelete="CASCADE"))
    scope_key: Mapped[str] = mapped_column(Text, default="", server_default="")
    model_alias: Mapped[str] = mapped_column(Text)
    context_fingerprint: Mapped[str] = mapped_column(Text)
    request_hash: Mapped[str] = mapped_column(Text)
    source_text: Mapped[str | None] = mapped_column(Text)
    equivalence_key: Mapped[str | None] = mapped_column(String(64))
    generation_global: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    generation_tenant: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    generation_model: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    generation_tags: Mapped[dict[str, int]] = mapped_column(
        JSONB, default=dict, server_default="{}"
    )
    tags: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list, server_default="{}")
    cache_version: Mapped[str] = mapped_column(Text, default="1", server_default="1")
    freshness_class: Mapped[str] = mapped_column(Text, default="stable", server_default="stable")
    lexicon_version: Mapped[str] = mapped_column(Text, default="legacy", server_default="legacy")
    ttl_seconds_used: Mapped[int | None] = mapped_column(Integer)
    embedding_model: Mapped[str] = mapped_column(Text)
    embedding_dimension: Mapped[int] = mapped_column(Integer, default=384, server_default="384")
    embedding: Mapped[list[float]] = mapped_column(Vector384())
    response: Mapped[dict[str, Any]] = mapped_column(JSONB)
    prompt_tokens: Mapped[int] = mapped_column(BigInteger)
    completion_tokens: Mapped[int] = mapped_column(BigInteger)
    original_cost: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    original_provider: Mapped[str] = mapped_column(Text)
    original_model: Mapped[str] = mapped_column(Text)
    original_deployment: Mapped[str | None] = mapped_column(Text)
    quality_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    hit_count: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    last_hit_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    size_bytes: Mapped[int] = mapped_column(Integer)
    source_request_id: Mapped[uuid.UUID] = mapped_column(Uuid)


class CacheGeneration(Base):
    __tablename__ = "cache_generations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "scope_type",
            "scope_value",
            name="uq_cache_generation",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint("scope_type IN ('global','tenant','model','tag')", name="generation_scope"),
        CheckConstraint("(scope_type = 'global') = (tenant_id IS NULL)", name="generation_tenant"),
        CheckConstraint("generation >= 0", name="generation_nonnegative"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE")
    )
    scope_type: Mapped[str] = mapped_column(Text)
    scope_value: Mapped[str] = mapped_column(Text, default="", server_default="")
    generation: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class CacheInvalidation(Base):
    __tablename__ = "cache_invalidations"
    __table_args__ = (
        CheckConstraint(
            "actor_type IN ('admin','tenant_key','customer')", name="invalidation_actor"
        ),
        Index("ix_invalidations_tenant_created", "tenant_id", "created_at", "id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    actor_type: Mapped[str] = mapped_column(Text)
    actor_id: Mapped[str] = mapped_column(Text)
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    scope: Mapped[str] = mapped_column(Text)
    target: Mapped[str] = mapped_column(Text)
    generation_before: Mapped[int | None] = mapped_column(Integer)
    generation_after: Mapped[int | None] = mapped_column(Integer)
    entries_removed: Mapped[int | None] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(200), default="", server_default="")
    request_id: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
