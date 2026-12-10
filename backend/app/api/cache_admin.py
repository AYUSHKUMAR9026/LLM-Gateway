from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime

from app.core.auth import authenticate_admin
from app.core.errors import GatewayError
from app.repositories.cache_stats import statistics
from app.services.cache import CacheService

router = APIRouter(prefix="/admin/cache", dependencies=[Depends(authenticate_admin)])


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
