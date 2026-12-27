"""Administrative and tenant-isolated cache controls. Never persist request bodies."""

import json
import logging
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, ValidationError
from sqlalchemy import delete, func, select, text

from app.core.auth import AuthContext, authenticate, authenticate_admin
from app.core.errors import GatewayError
from app.db.models import CacheEntry, CacheGeneration, CacheInvalidation, Tenant
from app.observability.context import inc
from app.quality.cascade import quality_profile
from app.quality.settings import QualitySettings
from app.routing.features import ADAPTIVE_VERSION
from app.routing.reasoning import effective_effort
from app.schemas.cache_invalidation import AdminInvalidation, CachePurge, Invalidation
from app.services.cache import CacheService
from app.services.cache_generations import ZERO_GENERATIONS
from app.services.cache_policy import keys, legacy_request_key, parse_tags
from app.services.limits import LimitService

admin_router = APIRouter(prefix="/admin/cache", dependencies=[Depends(authenticate_admin)])
tenant_router = APIRouter(prefix="/v1/cache", dependencies=[Depends(authenticate)])


def rejected(request: Request, code: str, actor: str) -> None:
    request.state.cache_invalidation_rejected = True
    context: AuthContext | None = getattr(request.state, "auth_context", None)
    logging.getLogger("gateway").warning(
        "cache_invalidation_rejected",
        extra={
            "request_id": request.state.request_id,
            "actor_type": actor,
            "actor_id": str(context.api_key_id)
            if context
            else "admin"
            if actor == "admin"
            else "unknown",
            "tenant_id": str(context.tenant_id) if context else None,
            "code": code,
        },
    )


async def tenant_exists(request: Request, identity: UUID) -> Tenant:
    async with request.app.state.database.sessions() as session:
        tenant = await session.get(Tenant, identity)
    if tenant is None:
        raise GatewayError(404, "Tenant not found.", "tenant_not_found")
    return cast(Tenant, tenant)


async def invalidate(
    request: Request,
    data: Invalidation,
    tenant_id: UUID | None,
    actor_type: str,
    actor_id: str,
) -> dict[str, Any]:
    cache: CacheService = request.app.state.cache
    inc("cache_invalidations", data.scope)
    tenant = await tenant_exists(request, tenant_id) if tenant_id else None
    value = data.model or (data.tag or "").lower()
    alias = data.model or (data.request.model if data.request else None)
    if alias is not None:
        registry = request.app.state.gateway.models
        if alias == "auto":
            from app.routing.features import CONFIG as ROUTING_CONFIG

            # Invalidation operates on the virtual namespace without making a route.
            model = registry.models[0].model_copy(
                update={"name": "auto", "cache_version": ROUTING_CONFIG.policy_version}
            )
        elif data.request is not None:
            try:
                model, _ = request.app.state.gateway.resolve(data.request, None)
            except GatewayError:
                raise GatewayError(400, "Invalid cache model alias.", "invalid_model") from None
        else:
            model = next((m for m in registry.models if m.name == alias), None)
        if model is None or (
            actor_type in ("tenant_key", "customer")
            and tenant is not None
            and tenant.allowed_models is not None
            and (
                model.name not in tenant.allowed_models
                if alias != "auto"
                else not any(
                    m.routing and m.enabled and m.name in tenant.allowed_models
                    for m in registry.models
                )
            )
        ):
            raise GatewayError(400, "Invalid cache model alias.", "invalid_model")
    if data.scope != "request":
        audit = await cache.generations.bump(
            tenant_id,
            data.scope,
            value,
            actor_type=actor_type,
            actor_id=actor_id,
            reason=data.reason,
            request_id=request.state.request_id,
        )
    else:
        assert data.request is not None and tenant is not None and model is not None
        tags, valid = parse_tags(request.headers.get("X-Gateway-Cache-Tags", ""))
        if not valid:
            raise GatewayError(400, "Invalid cache tags.", "invalid_cache_tags")
        # Explicit refresh belongs to this control endpoint, never normal traffic.
        await cache.generations.refresh()
        payload = data.request
        user = data.scope_user_id if data.scope_user_id is not None else payload.user
        if tenant.cache_scope == "user" and not user:
            raise GatewayError(400, "Request scope requires user id.", "scope_requires_user")
        scope_key = user or "" if tenant.cache_scope == "user" else ""
        vector = cache.generations.capture(tenant.id, model.name, tags)
        context = getattr(request.state, "auth_context", None)
        version = model.cache_version + (
            (
                context.provider_config_version
                + (":" + model.name if context.credential_mode == "byok" else "")
            )
            if context is not None
            else ""
        )
        if payload.reasoning_effort == "auto":
            version += (
                ":"
                + ADAPTIVE_VERSION
                + ":"
                + str(effective_effort(payload, model.provider, model.upstream_model))
            )
        try:
            key, _ = keys(
                payload,
                tenant.id,
                scope_key,
                vector,
                tags,
                version,
                routing_policy=(
                    request.headers.get("X-Gateway-Route-Policy", "")
                    if request.headers.get("X-Gateway-Route-Policy", "")
                    in ("cost", "balanced", "quality")
                    else tenant.routing_policy
                )
                if payload.model == "auto"
                else "",
                tier_hint=request.headers.get("X-Gateway-Route-Tier", ""),
                quality_profile=quality_profile(
                    payload,
                    AuthContext(
                        tenant.id,
                        tenant.slug,
                        tenant.id,
                        None,
                        **{name: getattr(tenant, name) for name in QualitySettings.model_fields},
                    ),
                    request.headers.get("X-Gateway-Cascade-Control", ""),
                    request.app.state.gateway.cascades.evaluator.version,
                ),
            )
        except ValueError:
            raise GatewayError(400, "Cannot compute request key.", "invalid_request") from None
        request_keys = [key]
        if vector == ZERO_GENERATIONS and not tags and version == "1":
            request_keys.append(legacy_request_key(payload, tenant.id, scope_key))
        removed = await cache.redis.command("DEL", *(cache.redis_key(k) for k in request_keys))
        async with cache.sessions.begin() as session:
            rows = await session.execute(
                delete(CacheEntry)
                .where(
                    CacheEntry.tenant_id == tenant.id,
                    CacheEntry.request_hash.in_(request_keys),
                )
                .returning(CacheEntry.id)
            )
            # A semantic row and its Redis copy represent one logical entry.
            count = max(len(rows.all()), int(removed or 0)) if removed is not None else None
            audit = CacheInvalidation(
                actor_type=actor_type,
                actor_id=actor_id,
                tenant_id=tenant.id,
                scope="request",
                target=key.rsplit(":", 1)[-1],
                entries_removed=count,
                reason=data.reason,
                request_id=request.state.request_id,
            )
            session.add(audit)
            await session.flush()
    return {
        "new_generation": audit.generation_after,
        "entries_removed": audit.entries_removed,
        "audit_id": str(audit.id),
    }


@admin_router.post("/invalidate")
async def admin_invalidate(request: Request, data: AdminInvalidation) -> dict[str, Any]:
    try:
        return await invalidate(request, data, data.tenant_id, "admin", "admin")
    except GatewayError as error:
        rejected(request, error.code, "admin")
        raise


@tenant_router.post("/invalidate")
async def tenant_invalidate(request: Request) -> dict[str, Any]:
    context: AuthContext = request.state.auth_context
    try:
        if not context.allow_self_service_invalidation:
            raise GatewayError(403, "Cache invalidation is disabled.", "invalidation_disabled")
        limits: LimitService = request.app.state.limits
        await limits.invalidate_rate(context)
        try:
            data = Invalidation.model_validate(await request.json())
        except (ValidationError, json.JSONDecodeError, UnicodeDecodeError):
            raise GatewayError(400, "Invalid invalidation body.", "invalid_request") from None
        if data.scope == "global":
            raise GatewayError(403, "Global invalidation requires admin.", "global_forbidden")
        return await invalidate(
            request, data, context.tenant_id, "tenant_key", str(context.api_key_id)
        )
    except GatewayError as error:
        rejected(request, error.code, "tenant_key")
        raise


@admin_router.post("/purge")
async def purge(request: Request, data: CachePurge) -> dict[str, int]:
    await tenant_exists(request, data.tenant_id)
    where = [CacheEntry.tenant_id == data.tenant_id, CacheEntry.created_at < data.older_than]
    if data.model is not None:
        where.append(CacheEntry.model_alias == data.model)
    cache: CacheService = request.app.state.cache
    async with cache.sessions.begin() as session:
        await session.execute(
            text("SELECT set_config('statement_timeout',:ms,true)"),
            {"ms": str(max(1, int(cache.settings.cache_cleanup_timeout_seconds * 1000)))},
        )
        victims = (
            select(CacheEntry.id)
            .where(*where)
            .order_by(CacheEntry.created_at, CacheEntry.id)
            .limit(data.limit)
            .with_for_update(skip_locked=True)
        )
        removed = await session.execute(
            delete(CacheEntry).where(CacheEntry.id.in_(victims)).returning(CacheEntry.id)
        )
        count = len(removed.all())
        remaining = await session.scalar(select(func.count()).select_from(CacheEntry).where(*where))
    return {"entries_removed": count, "remaining": remaining or 0}


@admin_router.get("/generations")
async def generations(request: Request, tenant_id: UUID | None = None) -> dict[str, Any]:
    query = select(CacheGeneration).order_by(CacheGeneration.updated_at, CacheGeneration.id)
    if tenant_id is not None:
        query = query.where(
            (CacheGeneration.tenant_id == tenant_id) | (CacheGeneration.tenant_id.is_(None))
        )
    async with request.app.state.database.sessions() as session:
        rows = (await session.scalars(query)).all()
    return {
        "data": [
            {
                "tenant_id": str(r.tenant_id) if r.tenant_id else None,
                "scope": r.scope_type,
                "target": r.scope_value,
                "generation": r.generation,
                "updated_at": r.updated_at.isoformat(),
            }
            for r in rows
        ]
    }


@admin_router.get("/invalidations")
async def invalidations(
    request: Request,
    tenant_id: UUID | None = None,
    scope: str | None = None,
    actor_type: str | None = None,
    start: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    end: Annotated[AwareDatetime | None, Query(alias="to")] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    if start is not None and end is not None and start >= end:
        raise GatewayError(400, "from must precede to.", "invalid_time_range")
    where = []
    for column, value in (
        (CacheInvalidation.tenant_id, tenant_id),
        (CacheInvalidation.scope, scope),
        (CacheInvalidation.actor_type, actor_type),
    ):
        if value is not None:
            where.append(column == value)
    if start is not None:
        where.append(CacheInvalidation.created_at >= start)
    if end is not None:
        where.append(CacheInvalidation.created_at < end)
    async with request.app.state.database.sessions() as session:
        total = await session.scalar(
            select(func.count()).select_from(CacheInvalidation).where(*where)
        )
        rows = (
            await session.scalars(
                select(CacheInvalidation)
                .where(*where)
                .order_by(CacheInvalidation.created_at.desc(), CacheInvalidation.id.desc())
                .limit(limit)
                .offset(offset)
            )
        ).all()
    return {
        "total": total or 0,
        "data": [
            {c.name: getattr(r, c.name) for c in CacheInvalidation.__table__.columns} for r in rows
        ],
    }
