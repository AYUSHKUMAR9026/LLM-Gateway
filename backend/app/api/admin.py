from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import AwareDatetime

from app import __version__
from app.core.auth import authenticate_admin
from app.core.errors import GatewayError
from app.repositories.keys import KeyRepository
from app.repositories.tenants import TenantRepository
from app.repositories.usage import GroupBy, UsageRepository
from app.schemas.admin import (
    AttemptView,
    KeyCreate,
    KeyCreated,
    KeyView,
    Page,
    TenantCachePatch,
    TenantCreate,
    TenantPatch,
    TenantView,
    UsageView,
)
from app.services.admin import AdminService
from app.services.calibration import CALIBRATION

router = APIRouter(prefix="/admin", dependencies=[Depends(authenticate_admin)])
Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=100)]


def service(request: Request) -> AdminService:
    return AdminService(
        request.app.state.database.sessions,
        request.app.state.settings,
        request.app.state.gateway.models,
        request.app.state.authenticator,
        request.app.state.invalidation,
    )


@router.get("/system")
async def system() -> dict[str, str]:
    return {"version": __version__}


@router.post("/tenants", status_code=201)
async def create_tenant(data: TenantCreate, request: Request) -> TenantView:
    result = await service(request).create_tenant(data)
    if result.cache_mode == "semantic":
        await request.app.state.cache.warm_lookup_pool()
    return result


@router.get("/tenants")
async def tenants(
    request: Request,
    offset: Offset = 0,
    limit: Limit = 50,
    status: Literal["active", "suspended"] | None = None,
    search: Annotated[str | None, Query(max_length=200)] = None,
) -> Page[TenantView]:
    async with request.app.state.database.sessions() as session:
        rows, total = await TenantRepository(session).page(
            offset, limit, status=status, search=search
        )
    return Page(
        data=[TenantView.model_validate(row) for row in rows],
        total=total,
        offset=offset,
        limit=limit,
    )


@router.get("/tenants/{tenant_id}")
async def tenant(tenant_id: UUID, request: Request) -> TenantView:
    return await service(request).tenant(tenant_id)


@router.patch("/tenants/{tenant_id}")
async def update_tenant(tenant_id: UUID, data: TenantPatch, request: Request) -> TenantView:
    return await service(request).update_tenant(tenant_id, data)


@router.post("/tenants/{tenant_id}/keys", status_code=201)
async def create_key(tenant_id: UUID, data: KeyCreate, request: Request) -> KeyCreated:
    return await service(request).create_key(tenant_id, data)


@router.patch("/tenants/{tenant_id}/cache")
async def update_cache(
    tenant_id: UUID, data: TenantCachePatch, request: Request, response: Response
) -> TenantView:
    result = await service(request).update_cache(tenant_id, data)
    if data.threshold is not None and float(data.threshold) < CALIBRATION["accept_threshold"]:
        response.headers["Warning"] = (
            "299 gateway: threshold below calibrated floor; false-hit risk accepted"
        )
    if result.cache_mode in ("semantic", "semantic_shadow"):
        await request.app.state.cache.warm_lookup_pool()
    return result


@router.get("/tenants/{tenant_id}/keys")
async def keys(
    tenant_id: UUID, request: Request, offset: Offset = 0, limit: Limit = 50
) -> Page[KeyView]:
    await service(request).tenant(tenant_id)
    async with request.app.state.database.sessions() as session:
        rows, total = await KeyRepository(session).page(tenant_id, offset, limit)
    return Page(
        data=[KeyView.model_validate(row) for row in rows], total=total, offset=offset, limit=limit
    )


@router.post("/keys/{key_id}/revoke")
async def revoke(key_id: UUID, request: Request) -> KeyView:
    return await service(request).revoke(key_id)


@router.get("/usage")
async def usage(
    request: Request,
    tenant_id: UUID | None = None,
    model: str | None = None,
    provider: str | None = None,
    group_by: GroupBy = "day",
    start: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    end: Annotated[AwareDatetime | None, Query(alias="to")] = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[UsageView]:
    if start is not None and end is not None and start >= end:
        raise GatewayError(400, "from must precede to.", "invalid_time_range")
    async with request.app.state.database.sessions() as session:
        rows, total = await UsageRepository(session).aggregate(
            group_by, tenant_id, model, provider, start, end, offset, limit
        )
    for row in rows:
        value = row["group"]
        row["group"] = (
            value.isoformat()
            if isinstance(value, datetime)
            else (str(value) if value is not None else None)
        )
        row["p95_latency_ms"] = Decimal(str(row["p95_latency_ms"]))
    return Page(
        data=[UsageView.model_validate(row) for row in rows],
        total=total,
        offset=offset,
        limit=limit,
    )


@router.get("/requests/{request_id}/attempts")
async def attempts(request_id: UUID, request: Request) -> list[AttemptView]:
    async with request.app.state.database.sessions() as session:
        rows = await UsageRepository(session).attempts(request_id)
    return [AttemptView.model_validate(row) for row in rows]


@router.get("/deployments")
async def deployments(request: Request) -> list[dict[str, object]]:
    gateway = request.app.state.gateway
    result = []
    for model in gateway.models.models:
        for deployment in model.routes():
            state = await gateway.health.snapshot(deployment.id)
            result.append(
                {
                    **deployment.model_dump(exclude={"mock"}),
                    "model": model.name,
                    "enabled": model.enabled and deployment.enabled and not state["disabled"],
                    "available": deployment.id in gateway.available,
                    **state,
                }
            )
    return result


@router.post("/deployments/{deployment_id}/{action}")
async def deployment_override(
    deployment_id: str, action: str, request: Request
) -> dict[str, object]:
    if action not in ("disable", "enable", "reset-circuit"):
        raise GatewayError(404, "Unknown deployment action.", "not_found")
    gateway = request.app.state.gateway
    if not any(d.id == deployment_id for m in gateway.models.models for d in m.routes()):
        raise GatewayError(404, "Unknown deployment.", "not_found")
    await gateway.health.override(deployment_id, action)
    rows = await deployments(request)
    return next(row for row in rows if row["id"] == deployment_id)
