from typing import Any

from fastapi import APIRouter, Request

from app.services.gateway import Gateway

router = APIRouter()


@router.get("/healthz")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def ready(request: Request) -> dict[str, Any]:
    gateway: Gateway = request.app.state.gateway
    return {
        "status": "ready",
        "providers": {
            name: {"configured": name in gateway.providers}
            for name in ("mock", "openai", "groq", "gemini")
        },
    }
