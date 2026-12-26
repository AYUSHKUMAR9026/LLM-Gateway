from typing import Any

from fastapi import APIRouter, Request

from app.services.auth import model_allowed
from app.services.gateway import Gateway

router = APIRouter()


@router.get("/models")
async def list_models(request: Request) -> dict[str, Any]:
    gateway: Gateway = getattr(request.state, "customer_gateway", request.app.state.gateway)
    return {
        "object": "list",
        "data": [
            {"id": model.name, "object": "model", "created": 0, "owned_by": model.provider}
            for model in gateway.models.models
            if model.enabled and model_allowed(request.state.auth_context, model.name)
        ]
        + (
            [{"id": "auto", "object": "model", "created": 0, "owned_by": "gateway"}]
            if request.state.auth_context.routing_mode == "on"
            and gateway.router.models(request.state.auth_context)
            else []
        ),
    }
