"""Administrative quality controls. Evaluation never calls models or logs content."""

from dataclasses import asdict
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core.auth import authenticate_admin
from app.core.errors import GatewayError
from app.db.models import Tenant
from app.quality.evaluator import EvaluationInput, Evaluator
from app.quality.settings import QualitySettings
from app.schemas.chat import Message

router = APIRouter(prefix="/admin", dependencies=[Depends(authenticate_admin)])


class EvaluationBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    messages: list[Message] = Field(min_length=1, max_length=1000)
    params: dict[str, Any] = Field(default_factory=dict)
    response_text: str = Field(max_length=1000000)
    finish_reason: str = Field(default="stop", max_length=50)


@router.post("/quality/evaluate")
async def evaluate(body: EvaluationBody) -> dict[str, Any]:
    # Construct a narrow input rather than forwarding arbitrary caller parameters.
    maximum = body.params.get("max_tokens")
    fmt = body.params.get("response_format")
    result = Evaluator().evaluate(
        EvaluationInput(
            tuple(m.text for m in body.messages),
            maximum if isinstance(maximum, int) and maximum > 0 else None,
            fmt if isinstance(fmt, dict) else None,
        ),
        body.response_text,
        finish_reason=body.finish_reason,
    )
    return {**asdict(result), "limitation": "Quality evaluation is not a correctness guarantee."}


@router.patch("/tenants/{tenant_id}/quality")
async def patch(tenant_id: UUID, body: dict[str, Any], request: Request) -> dict[str, Any]:
    async with request.app.state.database.sessions.begin() as session:
        tenant = await session.get(Tenant, tenant_id)
        if tenant is None:
            raise GatewayError(404, "Tenant not found.", "tenant_not_found")
        current = {name: getattr(tenant, name) for name in QualitySettings.model_fields}
        try:
            updated = QualitySettings.model_validate({**current, **body})
        except ValidationError:
            raise GatewayError(
                400, "Invalid quality settings.", "invalid_quality_settings"
            ) from None
        if updated.judge_mode != "off":
            model = next(
                (
                    m
                    for m in request.app.state.gateway.models.models
                    if m.name == updated.judge_model
                ),
                None,
            )
            if (
                model is None
                or not model.enabled
                or (tenant.allowed_models is not None and model.name not in tenant.allowed_models)
            ):
                raise GatewayError(400, "Judge model is not allowed.", "invalid_judge_model")
        for name, value in updated.model_dump().items():
            setattr(tenant, name, value)
    await request.app.state.invalidation.invalidate(tenant_id=tenant_id)
    return updated.model_dump()
