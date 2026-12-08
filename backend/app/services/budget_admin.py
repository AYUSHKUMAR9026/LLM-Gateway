from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from app.core.auth import AuthContext
from app.db.models import Tenant
from app.repositories.budgets import BudgetRepository
from app.repositories.limits import LimitsRepository
from app.schemas.limits import BudgetSettings, RateLimits
from app.services.admin import missing
from app.services.invalidation import AuthInvalidation
from app.services.limits import Admission, LimitService, currency, period_bounds, units


class LimitsAdmin:
    def __init__(self, limits: LimitService, invalidation: AuthInvalidation) -> None:
        self.limits, self.invalidation = limits, invalidation

    async def rates(self, scope: str, identity: UUID, data: RateLimits | None = None) -> RateLimits:
        async with self.limits.sessions.begin() as session:
            repo = LimitsRepository(session)
            resource = await repo.resource(scope, identity)
            if resource is None:
                raise missing()
            if data is not None:
                await repo.update(resource, data.model_dump())
            result = RateLimits.model_validate(resource)
        if data is not None:
            await self.invalidation.invalidate(
                tenant_id=identity if scope == "tenants" else None,
                key_id=identity if scope == "keys" else None,
            )
        return result

    async def tenant(self, identity: UUID, data: BudgetSettings | None = None) -> Tenant:
        async with self.limits.sessions.begin() as session:
            tenant = await session.get(Tenant, identity)
            if tenant is None:
                raise missing()
            if data is not None:
                await LimitsRepository(session).update(
                    tenant,
                    {
                        "monthly_budget": data.monthly_budget,
                        "budget_enforcement": data.enforcement,
                        "budget_warn_thresholds": data.warn_thresholds,
                    },
                )
        if data is not None:
            await self.invalidation.invalidate(tenant_id=identity)
        return tenant

    def admission(self, tenant: Tenant) -> Admission:
        context = AuthContext(
            tenant.id,
            tenant.slug,
            UUID(int=0),
            None,
            monthly_budget=tenant.monthly_budget,
            budget_enforcement=tenant.budget_enforcement,
            budget_warn_thresholds=tuple(tenant.budget_warn_thresholds),
        )
        return Admission(context, "admin", period_bounds(datetime.now(UTC))[0], 0, 0, [0] * 4)

    async def snapshot(self, tenant: Tenant) -> dict[str, Any]:
        admission = self.admission(tenant)
        value = await self.limits.budget(admission, "read", 0)
        if value is not None:
            await self.limits.persist_events(tenant.id, admission.period)
        spend, reserved = (int(value[1]), int(value[2])) if value else (0, 0)
        budget = units(tenant.monthly_budget) if tenant.monthly_budget is not None else None
        async with self.limits.sessions() as session:
            events, _ = await BudgetRepository(session).events(tenant.id, period=admission.period)
        return {
            "tenant_id": tenant.id,
            "monthly_budget": tenant.monthly_budget,
            "enforcement": tenant.budget_enforcement,
            "warn_thresholds": tenant.budget_warn_thresholds,
            "current_period": admission.period,
            "spend": currency(spend),
            "reserved": currency(reserved),
            "remaining": currency(max(0, budget - spend - reserved))
            if budget is not None
            else None,
            "percent_used": currency(spend + reserved) / tenant.monthly_budget * 100
            if tenant.monthly_budget
            else (100 if budget == 0 else None),
            "state": value[3] if value else "ok",
            "accounting_available": value is not None,
            "last_events": [event_view(event) for event in events],
        }


def event_view(event: Any) -> dict[str, Any]:
    return {
        name: getattr(event, name)
        for name in (
            "id",
            "tenant_id",
            "period_start",
            "kind",
            "threshold_percent",
            "spend_at_event",
            "budget_at_event",
            "created_at",
        )
    }
