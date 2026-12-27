"""Content-free, typed dashboard analytics and request browser contracts."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Generic, Literal, TypeVar
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.schemas.admin import AttemptView

Dimension = Literal[
    "model", "provider", "tier", "cache_status", "outcome", "tenant", "route_engine"
]
BaselinePriceSource = Literal["request_snapshot", "rollup_estimate", "mixed", "unavailable"]
Metric = Literal[
    "requests",
    "cost",
    "total_savings",
    "cache_saved_cost",
    "routing_cascade_savings",
    "cache_hit_rate",
    "cache_hit_rate_all",
    "quality_pass_rate",
    "escalation_rate",
    "error_rate",
    "p50_latency_ms",
    "p95_latency_ms",
    "prompt_tokens",
    "completion_tokens",
]


def current_hour() -> datetime:
    return datetime.now(UTC).replace(minute=0, second=0, microsecond=0)


class AnalyticsFilters(BaseModel):
    # FastAPI supplies sibling query parameters (metric, by, pagination) as well.
    model_config = ConfigDict(populate_by_name=True, extra="ignore")
    start: AwareDatetime = Field(
        default_factory=lambda: current_hour() - timedelta(days=1), alias="from"
    )
    end: AwareDatetime = Field(default_factory=current_hour, alias="to")
    tenant_id: UUID | None = None
    model: str | None = Field(default=None, max_length=200)
    provider: str | None = Field(default=None, max_length=100)
    tier: str | None = Field(default=None, max_length=30)
    cache_status: str | None = Field(default=None, max_length=100)
    outcome: str | None = Field(default=None, max_length=100)
    cascade_outcome: str | None = Field(default=None, max_length=100)
    route_engine: str | None = Field(default=None, max_length=30)

    @model_validator(mode="after")
    def range(self) -> "AnalyticsFilters":
        self.start, self.end = self.start.astimezone(UTC), self.end.astimezone(UTC)
        if not timedelta(0) < self.end - self.start <= timedelta(days=93):
            raise ValueError("Time range must be positive and no longer than 93 days")
        if any(t.minute or t.second or t.microsecond for t in (self.start, self.end)):
            raise ValueError("Analytics ranges must align to UTC hours")
        return self


class Metrics(BaseModel):
    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost: Decimal = Decimal(0)
    baseline_cost: Decimal = Decimal(0)
    baseline_snapshot_requests: int = 0
    baseline_estimated_requests: int = 0
    baseline_coverage: float | None = None
    baseline_price_source: BaselinePriceSource = "unavailable"
    cache_saved_cost: Decimal = Decimal(0)
    routing_cascade_savings: Decimal = Decimal(0)
    total_savings: Decimal = Decimal(0)
    savings_percent: float | None = None
    cache_hits: int = 0
    cache_eligible: int = 0
    cache_hit_rate: float | None = None
    cache_hit_rate_all: float | None = None
    quality_pass: int = 0
    quality_evaluated: int = 0
    quality_pass_rate: float | None = None
    escalations: int = 0
    escalation_rate: float | None = None
    error_count: int = 0
    error_rate: float | None = None
    p50_latency_ms: float | None = None
    p95_latency_ms: float | None = None
    average_latency_ms: float | None = None


class AnalyticsWindow(BaseModel):
    start: datetime
    end: datetime
    source: Literal["usage_rollups_hourly"] = "usage_rollups_hourly"
    timezone: Literal["UTC"] = "UTC"
    freshness: str = "Eventually consistent; refresh with the rollup job."


class Overview(BaseModel):
    window: AnalyticsWindow
    current: Metrics
    previous: Metrics
    delta_percent: dict[str, float | None]
    demo_tenants_present: bool
    rollup_completed_at: datetime | None


class Savings(BaseModel):
    window: AnalyticsWindow
    metrics: Metrics
    definitions: dict[str, str]


class SeriesPoint(BaseModel):
    time: datetime
    group: str | None
    value: Decimal | float | int | None


class Timeseries(BaseModel):
    window: AnalyticsWindow
    metric: Metric
    interval: Literal["hour", "day"]
    group_by: Dimension | None
    data: list[SeriesPoint]
    limit: int
    offset: int
    has_more: bool


class DistributionItem(BaseModel):
    group: str
    metrics: Metrics


class Distribution(BaseModel):
    window: AnalyticsWindow
    by: Dimension
    data: list[DistributionItem]
    limit: int
    offset: int
    has_more: bool


class RequestView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    created_at: datetime
    tenant_id: UUID
    api_key_id: UUID
    requested_model: str
    resolved_model: str | None
    provider: str | None
    deployment_id: str | None
    status: str
    http_status: int
    error_type: str | None
    prompt_tokens: int
    completion_tokens: int
    cost: Decimal
    latency_ms: Decimal
    stream: bool
    cache_status: str | None
    saved_cost: Decimal | None
    routed_tier: str | None
    final_tier: str | None
    route_engine: str | None
    cascade_outcome: str | None
    quality_verdict: str | None


class CascadeStepView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    step_number: int
    tier: str
    model: str
    deployment: str | None
    prompt_tokens: int
    completion_tokens: int
    cost: Decimal
    latency_ms: float
    verdict: str
    score: float
    failed_checks: list[str]
    decision: str
    reason: str


class JudgeView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    judge_model: str
    tokens: int
    cost: Decimal
    latency_ms: float
    verdict: str | None
    deterministic_verdict: str | None
    score: int | None
    status: str


class RequestDetail(RequestView):
    attempts: list[AttemptView]
    cascade_steps: list[CascadeStepView]
    judge_calls: list[JudgeView]
    route_policy: str | None
    router_version: str | None
    route_reasons: list[str] | None
    route_overridden_by: str | None
    route_latency_us: int | None
    route_confidence: Decimal | None
    cache_similarity: Decimal | None
    cache_entry_id: UUID | None
    cache_skip_reason: str | None
    execution_diagnostics: dict[str, Any] | None = None
    cache_lookup_reason: str | None = None
    cache_write_status: str | None = None
    time_to_first_token_ms: Decimal | None
    evaluation_latency_us: int | None
    quality_score: float | None
    quality_failed_checks: list[str] | None
    quality_source: str | None
    cost_final_step: Decimal | None
    cost_cascade_overhead: Decimal | None
    limits_snapshot: None = Field(default=None, description="Not retained in historical logs.")
    budget_snapshot: None = Field(default=None, description="Not retained in historical logs.")


class AuditView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    actor: str
    actor_type: Literal["session", "token", "customer"]
    action: str
    target_type: str
    target_id: str | None
    tenant_id: UUID | None
    reason: str | None
    ip: str | None
    request_id: str
    created_at: datetime
    outcome: str


T = TypeVar("T")


class BrowserWindow(BaseModel):
    start: datetime | None
    end: datetime | None
    timezone: Literal["UTC"] = "UTC"


class CursorPage(BaseModel, Generic[T]):
    data: list[T]
    next_cursor: str | None
    limit: int
    window: BrowserWindow
