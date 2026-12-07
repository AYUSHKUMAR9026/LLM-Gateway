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
    data = {
        "status": "ready" if connected else "not_ready",
        "database": {"connected": connected},
        "providers": {
            name: {"configured": name in gateway.providers}
            for name in ("mock", "openai", "groq", "gemini")
        },
    }
    if not connected:
        data.update(error_body("The database is not ready.", "database_unavailable"))
    return JSONResponse(data, status_code=200 if connected else 503)
