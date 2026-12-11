from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime

from app.core.auth import authenticate_admin
from app.core.errors import GatewayError
from app.repositories.cache_stats import statistics
from app.services.cache import CacheService
from app.services.calibration import CALIBRATION

router = APIRouter(prefix="/admin/cache", dependencies=[Depends(authenticate_admin)])


@router.get("/freshness/stats")
async def freshness_stats(request: Request) -> dict[str, Any]:
    cache: CacheService = request.app.state.cache
    return cache.freshness_statistics()


@router.get("/calibration")
async def calibration(request: Request) -> dict[str, Any]:
    cache: CacheService = request.app.state.cache
    return {
        "calibration": CALIBRATION,
        "accept_threshold": cache.settings.cache_similarity_threshold,
        "candidate_threshold": cache.settings.cache_candidate_threshold,
        "guard_profile": cache.settings.cache_match_guard_profile,
        "guard_version": cache.pair_guards.version,
        "disabled_guards": cache.pair_guards.disabled,
        "verifier": {
            "enabled": cache.verifier is not None,
            "threshold": cache.settings.cache_verifier_threshold,
            "model_path": str(cache.settings.cache_verifier_model_path),
            "timeout_ms": cache.settings.cache_verifier_timeout_ms,
        },
    }


@router.get("/stats")
async def stats(
    request: Request,
    tenant_id: UUID | None = None,
    model: str | None = None,
    start: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    end: Annotated[AwareDatetime | None, Query(alias="to")] = None,
    group_by: Literal["day", "model", "tenant"] = "day",
) -> dict[str, Any]:
    if start is not None and end is not None and start >= end:
        raise GatewayError(400, "from must precede to.", "invalid_time_range")
    async with request.app.state.database.sessions() as session:
        result = await statistics(session, tenant_id, model, start, end, group_by)
    cache: CacheService = request.app.state.cache
    result.update(await cache.statistics(tenant_id, model, start, end))
    result["entry_count"] = (
        result["semantic_storage"]["entry_count"] + result["exact_only_storage"]["entry_count"]
    )
    result["total_size_bytes"] = (
        result["semantic_storage"]["total_size_bytes"]
        + result["exact_only_storage"]["total_size_bytes"]
    )
    return result
