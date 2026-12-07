from typing import Any

from fastapi import APIRouter, Request

from app.services.gateway import Gateway

router = APIRouter()


@router.get("/models")
async def list_models(request: Request) -> dict[str, Any]:
    gateway: Gateway = request.app.state.gateway
    return {
        "object": "list",
        "data": [
            {"id": model.name, "object": "model", "created": 0, "owned_by": model.provider}
            for model in gateway.models.models
            if model.enabled
        ],
    }
