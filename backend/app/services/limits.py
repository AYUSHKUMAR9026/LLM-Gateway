import asyncio
import logging
import math
from collections import Counter, deque
from collections.abc import Awaitable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from typing import Any, cast
from uuid import UUID, uuid4

from app.core.auth import AuthContext
from app.core.config import Settings
from app.core.errors import GatewayError
from app.db.session import SessionFactory
from app.observability.context import gauge, inc
from app.registry.models import ModelRegistry
from app.repositories.budgets import BudgetRepository
from app.schemas.chat import ChatRequest
from app.services import limit_scripts
from app.services.cost import calculate_cost, estimate_usage
from app.services.redis_runtime import RedisRuntime
from app.services.usage_logger import UsageLogger

SCALE = Decimal(100_000_000)
PERIOD_TTL = 62 * 86400


async def cancel_background_task(task: asyncio.Task[None]) -> None:
    # Background cleanup can consume cancellation when an awaited child finishes
    # in the same turn. Never block forever on that first cancellation request.
    while not task.done():
        task.cancel()
        await asyncio.wait({task}, timeout=0.05)
    await asyncio.gather(task, return_exceptions=True)


def units(value: Decimal) -> int:
    return int((value * SCALE).to_integral_value(rounding=ROUND_CEILING))


def currency(value: int) -> Decimal:
    return Decimal(value) / SCALE


def period_bounds(now: datetime) -> tuple[datetime, datetime]:
    start = now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = (
        start.replace(year=start.year + 1, month=1)
        if start.month == 12
        else start.replace(month=start.month + 1)
    )
    return start, end


def effective_limits(context: AuthContext, settings: Settings) -> list[int]:
    if context.resolved_limits is not None:
        return list(context.resolved_limits)

    def resolve(*values: int | None) -> int:
        return next(value for value in values if value is not None)

    limits = [
        resolve(context.key_rpm, context.tenant_rpm, settings.default_rpm),
        resolve(context.key_tpm, context.tenant_tpm, settings.default_tpm),
        resolve(context.tenant_rpm, settings.default_rpm),
        resolve(context.tenant_tpm, settings.default_tpm),
    ]
    if context.credential_mode == "byok":
        ceilings = [settings.byok_max_rpm, settings.byok_max_tpm] * 2
        return [
            min(value or ceiling, ceiling) for value, ceiling in zip(limits, ceilings, strict=True)
        ]
    return limits


@dataclass
class Admission:
    context: AuthContext
    id: str
    period: datetime
    tokens: int
    estimated_cost: int
    limits: list[int]
    headers: dict[str, str] = field(default_factory=dict)
    rate_reserved: bool = False
    budget_reserved: bool = False
    unreserved_top_ups: int = 0


class LimitService:
    def __init__(
        self,
        redis: RedisRuntime,
        sessions: SessionFactory,
        settings: Settings,
        models: ModelRegistry,
    ) -> None:
        self.redis, self.sessions, self.settings, self.models = redis, sessions, settings, models
        self.counters: Counter[str] = Counter()
        self.task: asyncio.Task[None] | None = None
        self.background: RedisRuntime | None = None
        self.writer: UsageLogger | None = None
        self.pending: deque[tuple[Admission, int, int, int]] = deque()
        self.retry_event = asyncio.Event()
        self.retry_task: asyncio.Task[None] | None = None
        self._samples: dict[UUID, tuple[int, int]] = {}

    async def start(self) -> None:
        for name, source in (
            ("rate", limit_scripts.RATE),
            ("combined", limit_scripts.COMBINED),
            ("top_up", limit_scripts.TOP_UP),
            ("judge_rate", limit_scripts.JUDGE_RATE),
            ("budget", limit_scripts.BUDGET),
            ("initialize", limit_scripts.INITIALIZE),
            ("acquire", limit_scripts.ACQUIRE),
            ("release_rebuild", limit_scripts.RELEASE_REBUILD),
            ("outbox_read", limit_scripts.OUTBOX_READ),
            ("outbox_ack", limit_scripts.OUTBOX_ACK),
            ("reap", limit_scripts.REAP),
        ):
            # Startup must remain possible in fail-closed mode; readiness/admission report 503.
            try:
                await self.redis.load(name, source)
            except GatewayError:
                pass
        self.retry_task = asyncio.create_task(self._retry_loop(), name="accounting-retry")
        maintenance = self
        if self.background is not None:
            self.background.scripts = self.redis.scripts
            maintenance = LimitService(self.background, self.sessions, self.settings, self.models)
            maintenance.counters = self.counters
        self.task = asyncio.create_task(maintenance._maintenance(), name="budget-maintenance")

    async def close(self) -> None:
        if self.retry_task:
            await cancel_background_task(self.retry_task)
        if self.pending:
            logging.getLogger("gateway").warning(
                "accounting_retry_pending_at_shutdown", extra={"count": len(self.pending)}
            )
        if self.task:
            await cancel_background_task(self.task)

    def base(self, tenant_id: UUID) -> str:
        return f"{self.settings.redis_prefix}:{{{tenant_id}}}"

    def budget_keys(self, tenant_id: UUID, period: datetime) -> list[str]:
        base = f"{self.base(tenant_id)}:budget:{period:%Y-%m}"
        return [
            base + suffix
            for suffix in (":counter", ":reservations", ":expiry", ":done", ":events", ":delivered")
        ]

    def rate_keys(self, admission: Admission) -> list[str]:
        base = self.base(admission.context.tenant_id)
        key = f"{base}:key:{admission.context.api_key_id}"
        return [
            f"{key}:rpm",
            f"{key}:tpm",
            f"{base}:rpm",
            f"{base}:tpm",
            f"{base}:rate-reservation:{admission.id}",
        ]

    async def invalidate_rate(self, context: AuthContext) -> None:
        base = f"{self.base(context.tenant_id)}:cache-invalidation:{context.api_key_id}"
        rpm = self.settings.cache_invalidation_rpm
        result = cast(
            list[Any] | None,
            await self.redis.script(
                "rate",
                [
                    base + suffix
                    for suffix in (":rpm", ":tpm", ":tenant-rpm", ":tenant-tpm", ":reservation")
                ],
                ["", "reserve", 0, 120, rpm, 0, 0, 0, rpm, 0, 0, 0],
            ),
        )
        if result is None:
            raise GatewayError(
                503, "Invalidation rate limiter unavailable.", "invalidation_unavailable"
            )
        if not result[0]:
            error = GatewayError(429, "Too many invalidations.", "invalidation_rate_limited")
            error.headers["Retry-After"] = str(result[2])
            raise error

    def estimate(self, body: ChatRequest, context: AuthContext, model_name: str) -> tuple[int, int]:
        primary = next(m for m in self.models.models if m.name == model_name)
        prompt = estimate_usage(body, "").prompt_tokens
        output = min(
            body.max_tokens or self.settings.reservation_default_max_tokens,
            max(0, primary.context_window - prompt),
        )
        targets = [
            m.target(d)
            for m in self.models.chain(primary)
            if context.allowed_models is None or m.name in context.allowed_models
            for d in m.routes()
            if d.enabled
        ]
        price_in = max((m.input_price_per_1m for m in targets), default=Decimal(0))
        price_out = max((m.output_price_per_1m for m in targets), default=Decimal(0))
        return prompt + output, units(calculate_cost(prompt, output, price_in, price_out))

    async def rate(
        self,
        admission: Admission,
        mode: str,
        tokens: int,
        now: float | None = None,
    ) -> list[Any] | None:
        result = await self.redis.script(
            "rate", self.rate_keys(admission), self.rate_args(admission, mode, tokens, now)
        )
        return cast(list[Any] | None, result)

    def rate_args(
        self, admission: Admission, mode: str, tokens: int, now: float | None = None
    ) -> list[str | int]:
        ttl = max(
            self.settings.reservation_ttl_seconds,
            math.ceil(self.settings.request_deadline_seconds) + 60,
            120 * self.settings.rate_burst_multiplier,
        )
        return [
            str(now) if now is not None else "",
            mode,
            tokens,
            ttl,
            *admission.limits,
            *(self.capacity(n, i) for i, n in enumerate(admission.limits)),
        ]

    def capacity(self, limit: int, index: int) -> int:
        configured = (
            self.settings.default_rpm_burst if index % 2 == 0 else self.settings.default_tpm_burst
        )
        return configured if configured is not None else limit * self.settings.rate_burst_multiplier

    def rate_headers(self, result: list[Any]) -> dict[str, str]:
        headers = {}
        for indexes, suffix in (((0, 2), "Requests"), ((1, 3), "Tokens")):
            scopes = [result[3][i] for i in indexes if int(result[3][i][0]) > 0]
            value = min(scopes, key=lambda s: int(s[1])) if scopes else [0, 0, 0]
            for name, item in zip(("Limit", "Remaining", "Reset"), value, strict=True):
                headers[f"X-RateLimit-{name}-{suffix}"] = str(item)
        return headers

    async def initialize(self, tenant_id: UUID, period: datetime) -> bool:
        keys = self.budget_keys(tenant_id, period)
        lock = keys[0] + ":lock"
        token = uuid4().hex
        for _ in range(100):
            acquired = None
            initialized = False
            try:
                acquired = await self.redis.script("acquire", [keys[0], lock], [token])
                if acquired is None:
                    return False
                if acquired == 2:
                    return True
                if acquired == 1:
                    async with self.sessions() as session:
                        spend = await BudgetRepository(session).spend(
                            tenant_id, *period_bounds(period)
                        )
                    initialized = bool(
                        await self.redis.script(
                            "initialize",
                            [keys[0], lock, keys[1]],
                            [token, units(spend), PERIOD_TTL],
                        )
                    )
                    self.counters["rebuilds"] += 1
                    return initialized
            finally:
                # A lost acquire reply can also leave a lease owned by this token.
                if acquired is None or (acquired == 1 and not initialized):
                    try:
                        released = await self.redis.script("release_rebuild", [lock], [token])
                    except GatewayError:
                        released = None
                    if released is None:
                        self.counters["rebuild_release_failed"] += 1
            await asyncio.sleep(0.005)
        raise GatewayError(503, "Budget counter rebuild is busy.", "budget_unavailable")

    async def budget(
        self,
        admission: Admission,
        mode: str,
        amount: int,
        now: float | None = None,
    ) -> list[str] | None:
        context = admission.context
        if context.monthly_budget is None:
            return None
        if not await self.initialize(context.tenant_id, admission.period):
            return None
        args = self.budget_args(admission, mode, amount, now)
        result = cast(
            list[str] | None,
            await self.redis.script(
                "budget", self.budget_keys(context.tenant_id, admission.period), args
            ),
        )
        if result and result[0] == "missing":
            return await self.budget(admission, mode, amount, now)
        return result

    def budget_args(
        self, admission: Admission, mode: str, amount: int, now: float | None = None
    ) -> list[str | int]:
        context = admission.context
        budget = units(context.monthly_budget or Decimal(0))
        args: list[str | int] = [
            mode,
            admission.id,
            amount,
            budget,
            int(context.budget_enforcement == "hard"),
            PERIOD_TTL,
            str(now) if now is not None else "",
            self.settings.reservation_ttl_seconds,
        ]
        for threshold in context.budget_warn_thresholds:
            args.extend([threshold, (budget * threshold + 99) // 100])
        return args

    async def combined(
        self,
        admission: Admission,
        mode: str,
        tokens: int,
        amount: int,
        now: float | None = None,
    ) -> list[Any] | None:
        has_rate = any(admission.limits) if mode == "reserve" else admission.rate_reserved
        has_budget = (
            admission.context.monthly_budget is not None
            if mode == "reserve"
            else admission.budget_reserved
        )
        if not has_rate and not has_budget:
            return ["ok", [1, 0, 0, [[0, 0, 0]] * 4], []]
        args = [
            mode,
            int(has_rate),
            int(has_budget),
            *self.rate_args(admission, "reserve" if mode == "reserve" else "finish", tokens, now),
            *self.budget_args(admission, mode, amount, now),
        ]
        tenant = admission.context.tenant_id
        keys = [
            *self.rate_keys(admission),
            *self.budget_keys(tenant, admission.period),
            f"{self.base(tenant)}:rate-settled:{admission.id}",
        ]
        result = cast(list[Any] | None, await self.redis.script("combined", keys, args))
        if result and result[0] == "missing":
            if not await self.initialize(admission.context.tenant_id, admission.period):
                return None
            result = cast(list[Any] | None, await self.redis.script("combined", keys, args))
            if result and result[0] == "missing":
                return None
        return result

    async def admit(
        self,
        context: AuthContext,
        body: ChatRequest,
        model_name: str,
        request_id: UUID,
        *,
        created_at: datetime | None = None,
    ) -> Admission:
        tokens, cost = self.estimate(body, context, model_name)
        admission = Admission(
            context,
            str(request_id),
            period_bounds(created_at if created_at is not None else datetime.now(UTC))[0],
            tokens,
            cost,
            effective_limits(context, self.settings),
        )
        combined = await self.combined(admission, "reserve", tokens, cost)
        if combined is None:
            if not self.settings.redis_fail_open or context.credential_mode == "byok":
                raise GatewayError(503, "Redis accounting is unavailable.", "redis_unavailable")
            self.counters["skipped_rate_accounting"] += 1
            if context.monthly_budget is not None:
                self.counters["skipped_budget_accounting"] += 1
            admission.headers = self.rate_headers([1, 0, 0, [[0, 0, 0]] * 4])
            return admission
        outcome, result, budget = combined
        if outcome == "settled":
            raise GatewayError(503, "Admission has already been settled.", "redis_unavailable")
        admission.headers = self.rate_headers(result)
        if outcome == "rate_limited":
            self.counters["rate_limited"] += 1
            scope, kind = {
                1: ("key", "rpm"),
                2: ("key", "tpm"),
                3: ("tenant", "rpm"),
                4: ("tenant", "tpm"),
            }[int(result[1])]
            inc("rate_limit_rejections", scope, kind)
            error = GatewayError(
                429, f"{scope} {kind} limit exceeded.", "rate_limited", "rate_limit_exceeded"
            )
            error.headers = {**admission.headers, "Retry-After": str(result[2])}
            raise error
        if outcome == "blocked":
            inc("budget_events", "budget_exceeded")
            raise GatewayError(
                429,
                "The tenant monthly budget is exhausted.",
                "insufficient_quota",
                "insufficient_quota",
            )
        admission.rate_reserved = any(admission.limits)
        try:
            if budget and context.monthly_budget:
                from app.observability.context import METRICS

                metrics = METRICS.get()
                if metrics is not None and self.settings.metrics_tenant_label:
                    # Only startup-selected tenants may create a labeled budget series.
                    slug = context.tenant_slug
                    if ("budget_ratio", (slug,)) in metrics.children:
                        gauge("budget_ratio", int(budget[1]) / units(context.monthly_budget), slug)
                if budget[3] != "ok":
                    inc("budget_events", "warning")
        except Exception:
            inc("metrics_errors")
        admission.budget_reserved = bool(budget)
        if budget and budget[3] != "ok" and self.settings.budget_header_enabled:
            admission.headers["X-Gateway-Budget-State"] = budget[3]
        return admission

    async def top_up(self, admission: Admission, body: ChatRequest, model_name: str) -> str:
        """One atomic call per extra generation; never reconstruct a lost reservation."""
        tokens, amount = self.estimate(body, admission.context, model_name)
        if not any(admission.limits) and admission.context.monthly_budget is None:
            admission.tokens += tokens
            admission.estimated_cost += amount
            return "ok"
        if not admission.rate_reserved and not admission.budget_reserved:
            return self._top_up_unavailable(admission)
        args = [
            "top_up",
            int(admission.rate_reserved),
            int(admission.budget_reserved),
            *self.rate_args(admission, "reserve", tokens),
            *self.budget_args(admission, "reserve", amount),
        ]
        try:
            result = cast(
                list[Any] | None,
                await self.redis.script(
                    "top_up",
                    self.rate_keys(admission)
                    + self.budget_keys(admission.context.tenant_id, admission.period),
                    args,
                ),
            )
        except GatewayError:
            result = None
        if result is None:
            return self._top_up_unavailable(admission)
        outcome = str(result[0])
        if outcome == "ok":
            admission.tokens += tokens
            admission.estimated_cost += amount
        self.counters["top_up:" + outcome] += 1
        return outcome

    def _top_up_unavailable(self, admission: Admission) -> str:
        if not self.settings.redis_fail_open or admission.context.credential_mode == "byok":
            self.counters["top_up:blocked_redis_error"] += 1
            return "accounting_unavailable"
        # Keep the original reservation amount intact. Settlement uses actual total
        # usage, and the durable request/cascade rows feed the existing DB-led repair.
        admission.unreserved_top_ups += 1
        self.counters["top_up:skipped_redis_error"] += 1
        self.counters["skipped_budget_accounting"] += 1
        return "skipped_redis_error"

    async def finish(self, admission: Admission, tokens: int, cost: Decimal) -> None:
        # Redis errors after delivery never escape; retries are bounded and observable.
        try:
            result = await self.combined(admission, "finish", tokens, units(cost))
            if result is not None:
                return
        except asyncio.CancelledError:
            self._queue_reconcile(admission, tokens, cost)
            raise
        except Exception:
            pass
        self._queue_reconcile(admission, tokens, cost)

    def _queue_reconcile(self, admission: Admission, tokens: int, cost: Decimal) -> None:
        self.counters["reconcile_failed"] += 1
        logging.getLogger("gateway").warning("reservation_reconcile_failed")
        if len(self.pending) >= self.settings.redis_reconcile_queue_size:
            self.counters["reconcile_queue_overflow"] += 1
            logging.getLogger("gateway").error(
                "accounting_retry_queue_full", extra={"request_id": admission.id}
            )
            return
        self.pending.append((admission, tokens, units(cost), 0))
        self.retry_event.set()

    async def retry_pending(self) -> None:
        if self.writer is not None:
            await self.writer.flush()
        for _ in range(len(self.pending)):
            admission, tokens, amount, attempts = self.pending.popleft()
            try:
                result = await self.combined(admission, "pending", tokens, amount)
                if result is None:
                    raise RuntimeError("Redis unavailable")
                if result[0] == "pending":
                    async with self.sessions() as session:
                        repository = BudgetRepository(session)
                        logged = await repository.has_request(UUID(admission.id))
                        database = (
                            units(
                                await repository.spend(
                                    admission.context.tenant_id, *period_bounds(admission.period)
                                )
                            )
                            if logged
                            else 0
                        )
                    if logged:
                        # A lost reply or a rebuild may already include this log's cost.
                        # Record every repair, then release its held reservation without recharging.
                        adjusted = await self.budget(admission, "adjust", database)
                        if adjusted is None:
                            raise RuntimeError("Redis unavailable")
                    settled = await self.budget(
                        admission, "ack_db" if logged else "charge_pending", amount
                    )
                    if settled is None:
                        raise RuntimeError("Redis unavailable")
                self.counters["reconcile_retried"] += 1
            except asyncio.CancelledError:
                self.pending.appendleft((admission, tokens, amount, attempts))
                raise
            except Exception:
                if attempts < 2:
                    self.pending.append((admission, tokens, amount, attempts + 1))
                else:
                    self.counters["reconcile_retry_exhausted"] += 1
                    logging.getLogger("gateway").error(
                        "accounting_retry_exhausted", extra={"request_id": admission.id}
                    )

    async def _retry_loop(self) -> None:
        while True:
            await self.retry_event.wait()
            self.retry_event.clear()
            await asyncio.sleep(self.settings.redis_cooldown_seconds)
            try:
                await self.retry_pending()
            except Exception:
                self.counters["retry_worker_errors"] += 1
                logging.getLogger("gateway").warning("accounting_retry_worker_failed")
            if self.pending:
                self.retry_event.set()

    def sample_rejection(self, key_id: UUID, now: datetime | None = None) -> bool:
        minute = int((now or datetime.now(UTC)).timestamp()) // 60
        old_minute, count = self._samples.get(key_id, (minute, 0))
        count = count + 1 if old_minute == minute else 1
        if len(self._samples) >= self.settings.auth_cache_max_entries:
            self._samples.pop(next(iter(self._samples)))
        self._samples[key_id] = (minute, count)
        if count > self.settings.rejected_log_per_key_minute:
            self.counters["rejection_logs_suppressed"] += 1
            return False
        return True

    async def persist_events(self, tenant_id: UUID, period: datetime) -> None:
        keys = self.budget_keys(tenant_id, period)
        pending = cast(
            list[str] | None,
            await self.redis.script("outbox_read", keys[4:], []),
        )
        if not pending:
            return
        events = dict(zip(pending[::2], pending[1::2], strict=True))
        recorded: list[tuple[str, str]] = []
        async with self.sessions.begin() as session:
            for name, value in events.items():
                kind, threshold = name.split(":")
                spend, budget = value.split("|")
                inserted = await BudgetRepository(session).event(
                    tenant_id=tenant_id,
                    period_start=period,
                    kind=kind,
                    threshold_percent=int(threshold) if threshold else None,
                    spend_at_event=currency(int(spend)),
                    budget_at_event=currency(int(budget)),
                )
                if inserted:
                    recorded.append((kind, threshold))
        for kind, threshold in recorded:
            logging.getLogger("gateway").warning(
                "budget_event",
                extra={"tenant_id": str(tenant_id), "kind": kind, "threshold": threshold},
            )
        # Commit before acknowledgment. A concurrent new field invalidates this acknowledgment;
        # replay after crashes or races is safe through PostgreSQL's unique constraint.
        await self.redis.script("outbox_ack", keys[4:], [len(events), PERIOD_TTL])

    async def sweep(self) -> None:
        cursor = 0
        while True:

            async def scan_page(scan_cursor: int = cursor) -> tuple[int, list[str]]:
                return await cast(
                    Awaitable[tuple[int, list[str]]],
                    self.redis.client.scan(
                        cursor=scan_cursor,
                        match=self.settings.redis_prefix + ":*:budget:*",
                        count=1000,
                    ),
                )

            page = await self.redis.call(scan_page)
            if page is None:
                return
            cursor, keys = page
            for key in keys:
                if key.endswith(":expiry"):
                    base = key.removesuffix(":expiry")
                    await self.redis.script(
                        "reap", [base + ":counter", base + ":reservations", key], [""]
                    )
                elif key.endswith(":events"):
                    try:
                        tenant_id = UUID(key[key.rfind("{") + 1 : key.rfind("}")])
                        period = datetime.strptime(key.rsplit(":", 2)[1], "%Y-%m").replace(
                            tzinfo=UTC
                        )
                    except ValueError:
                        self.counters["invalid_outbox_key"] += 1
                        continue
                    await self.persist_events(tenant_id, period)
            if cursor == 0:
                return

    async def reconcile(self, admission: Admission) -> dict[str, int]:
        result = await self.budget(admission, "read", 0)
        if result is None:
            raise GatewayError(503, "Redis accounting is unavailable.", "redis_unavailable")
        async with self.sessions() as session:
            spend = await BudgetRepository(session).spend(
                admission.context.tenant_id, *period_bounds(admission.period)
            )
        database = units(spend)
        drift = int(result[1]) - database
        self.counters["drift_units"] += drift
        if abs(drift) > self.settings.budget_drift_tolerance:
            logging.getLogger("gateway").warning("budget_drift", extra={"drift_units": drift})
            await self.budget(admission, "adjust", database)
            await self.persist_events(admission.context.tenant_id, admission.period)
        return {"redis_units": int(result[1]), "database_units": database, "drift_units": drift}

    async def _maintenance(self) -> None:
        elapsed = self.settings.budget_reconcile_interval
        while True:
            try:
                async with self.sessions() as session:
                    tenants = await BudgetRepository(session).tenants()
                for tenant in tenants:
                    context = AuthContext(
                        tenant.id,
                        tenant.slug,
                        UUID(int=0),
                        None,
                        monthly_budget=tenant.monthly_budget,
                        budget_enforcement=tenant.budget_enforcement,
                        budget_warn_thresholds=tuple(tenant.budget_warn_thresholds),
                    )
                    admission = Admission(
                        context, "maintenance", period_bounds(datetime.now(UTC))[0], 0, 0, [0] * 4
                    )
                    await self.budget(admission, "read", 0)
                    await self.persist_events(tenant.id, admission.period)
                    if elapsed >= self.settings.budget_reconcile_interval:
                        await self.reconcile(admission)
                if elapsed >= self.settings.budget_reconcile_interval:
                    elapsed = 0
                # Outboxes and expirations outlive policy removal and UTC month rollover.
                await self.sweep()
            except Exception:
                logging.getLogger("gateway").warning("budget_maintenance_failed")
            await asyncio.sleep(self.settings.reservation_reaper_interval)
            elapsed += self.settings.reservation_reaper_interval
