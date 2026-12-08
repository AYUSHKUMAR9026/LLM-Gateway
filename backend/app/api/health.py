from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.core.errors import error_body
from app.services.gateway import Gateway

router = APIRouter()


@router.get("/healthz")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def ready(request: Request) -> JSONResponse:
    gateway: Gateway = request.app.state.gateway
    connected = await request.app.state.database.ready()
    redis_connected = await request.app.state.redis.ready()
    ready = connected and (redis_connected or request.app.state.settings.redis_fail_open)
    data = {
        "status": ("ready" if redis_connected else "degraded") if ready else "not_ready",
        "database": {"connected": connected},
        "redis": {"connected": redis_connected},
        "providers": {
            name: {"configured": name in gateway.providers}
            for name in ("mock", "openai", "groq", "gemini")
        },
    }
    if not connected:
        data.update(error_body("The database is not ready.", "database_unavailable"))
    return JSONResponse(data, status_code=200 if ready else 503)
