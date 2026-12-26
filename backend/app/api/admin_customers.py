from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, or_, select, update

from app.api.customer_providers import ConnectionView
from app.core.auth import authenticate_admin
from app.core.errors import GatewayError
from app.db.models import (
    AdminAuditLog,
    CustomerSession,
    CustomerUser,
    ProviderConnection,
    Tenant,
    TenantMembership,
    UsageRollupHourly,
)
from app.schemas.admin import Page

router = APIRouter(
    prefix="/admin/customers",
    tags=["Administrator customers"],
    dependencies=[Depends(authenticate_admin)],
)


class CustomerView(BaseModel):
    id: UUID
    tenant_id: UUID
    email: str
    full_name: str
    workspace: str
    status: str
    email_verified_at: datetime | None
    created_at: datetime


class StatusChange(BaseModel):
    status: Literal["active", "suspended"]


class CustomerSummary(BaseModel):
    registered: int
    active: int
    suspended: int
    registrations_last_30_days: int
    tenants_by_mode: dict[str, int]
    connections_by_provider: dict[str, int]
    requests_by_mode: dict[str, int]
    accounted_cost_by_mode: dict[str, Decimal]


@router.get("/summary")
async def summary(request: Request) -> CustomerSummary:
    async with request.app.state.database.sessions() as db:
        accounts = dict(
            (
                await db.execute(
                    select(CustomerUser.status, func.count()).group_by(CustomerUser.status)
                )
            ).all()
        )
        recent = await db.scalar(
            select(func.count())
            .select_from(CustomerUser)
            .where(CustomerUser.created_at >= datetime.now(UTC) - timedelta(days=30))
        )
        tenants = dict(
            (
                await db.execute(
                    select(Tenant.credential_mode, func.count()).group_by(Tenant.credential_mode)
                )
            ).all()
        )
        connections = dict(
            (
                await db.execute(
                    select(ProviderConnection.provider, func.count())
                    .where(
                        ProviderConnection.enabled.is_(True),
                        ProviderConnection.platform_disabled.is_(False),
                    )
                    .group_by(ProviderConnection.provider)
                )
            ).all()
        )
        usage = (
            await db.execute(
                select(
                    Tenant.credential_mode,
                    func.sum(UsageRollupHourly.requests),
                    func.sum(UsageRollupHourly.cost),
                )
                .join(Tenant, Tenant.id == UsageRollupHourly.tenant_id)
                .group_by(Tenant.credential_mode)
            )
        ).all()
        return CustomerSummary(
            registered=sum(accounts.values()),
            active=accounts.get("active", 0),
            suspended=accounts.get("suspended", 0),
            registrations_last_30_days=recent or 0,
            tenants_by_mode=tenants,
            connections_by_provider=connections,
            requests_by_mode={mode: requests for mode, requests, cost in usage},
            accounted_cost_by_mode={mode: cost for mode, requests, cost in usage},
        )


def view(user: CustomerUser, tenant: Tenant) -> CustomerView:
    return CustomerView(
        id=user.id,
        tenant_id=tenant.id,
        email=user.email,
        full_name=user.full_name,
        workspace=tenant.name,
        status=user.status,
        email_verified_at=user.email_verified_at,
        created_at=user.created_at,
    )


@router.get("")
async def customers(
    request: Request,
    search: Annotated[str | None, Query(max_length=200)] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> Page[CustomerView]:
    query = (
        select(CustomerUser, Tenant)
        .join(TenantMembership, TenantMembership.user_id == CustomerUser.id)
        .join(Tenant, Tenant.id == TenantMembership.tenant_id)
    )
    if search:
        query = query.where(
            or_(
                CustomerUser.full_name.ilike(f"%{search}%"),
                CustomerUser.email.ilike(f"%{search}%"),
                Tenant.name.ilike(f"%{search}%"),
            )
        )
    async with request.app.state.database.sessions() as db:
        total = await db.scalar(select(func.count()).select_from(query.subquery()))
        rows = await db.execute(
            query.order_by(CustomerUser.created_at.desc(), CustomerUser.id)
            .offset(offset)
            .limit(limit)
        )
        return Page(
            data=[view(user, tenant) for user, tenant in rows],
            total=total or 0,
            offset=offset,
            limit=limit,
        )


@router.patch("/{customer_id}/status")
async def change_status(customer_id: UUID, data: StatusChange, request: Request) -> CustomerView:
    async with request.app.state.database.sessions.begin() as db:
        row = (
            await db.execute(
                select(CustomerUser, Tenant)
                .join(TenantMembership, TenantMembership.user_id == CustomerUser.id)
                .join(Tenant, Tenant.id == TenantMembership.tenant_id)
                .where(CustomerUser.id == customer_id)
                .with_for_update(of=(CustomerUser, Tenant))
            )
        ).one_or_none()
        if row is None:
            raise GatewayError(404, "Customer not found.", "customer_not_found")
        user, tenant = row
        user.status = data.status
        tenant.status = data.status
        if data.status == "suspended":
            await db.execute(
                update(CustomerSession)
                .where(
                    CustomerSession.user_id == user.id,
                    CustomerSession.revoked_at.is_(None),
                )
                .values(revoked_at=datetime.now(UTC))
            )
        db.add(
            AdminAuditLog(
                actor=request.state.admin_actor,
                actor_type=request.state.admin_actor_type,
                action="customer." + data.status,
                target_type="customer",
                target_id=str(customer_id),
                tenant_id=tenant.id,
                request_id=request.state.request_id,
                outcome="success",
            )
        )
        result = view(user, tenant)
    await request.app.state.invalidation.invalidate(tenant_id=result.tenant_id)
    return result


@router.get("/{tenant_id}/providers")
async def provider_connections(tenant_id: UUID, request: Request) -> list[ConnectionView]:
    async with request.app.state.database.sessions() as db:
        rows = await db.scalars(
            select(ProviderConnection).where(ProviderConnection.tenant_id == tenant_id)
        )
        return [ConnectionView.model_validate(row) for row in rows]


@router.post("/{tenant_id}/providers/{connection_id}/disable")
async def disable_provider(
    tenant_id: UUID, connection_id: UUID, request: Request
) -> ConnectionView:
    async with request.app.state.database.sessions.begin() as db:
        row = await db.scalar(
            select(ProviderConnection)
            .where(
                ProviderConnection.tenant_id == tenant_id,
                ProviderConnection.id == connection_id,
            )
            .with_for_update()
        )
        if row is None:
            raise GatewayError(404, "Connection not found.", "connection_not_found")
        row.enabled = False
        row.platform_disabled = True
        row.revision += 1
        row.updated_at = datetime.now(UTC)
        return ConnectionView.model_validate(row)
