"""Platform ceilings and optional administrator-defined workspace restrictions."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings


class WorkspacePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    byok_allowed_providers: tuple[Literal["openai", "gemini", "groq"], ...] | None = None
    byok_allowed_models: tuple[str, ...] | None = None
    byok_max_rpm: int | None = Field(default=None, ge=1)
    byok_max_tpm: int | None = Field(default=None, ge=1)
    byok_max_connections: int | None = Field(default=None, ge=1)
    byok_max_api_keys: int | None = Field(default=None, ge=1)
    byok_max_concurrent: int | None = Field(default=None, ge=1)
    cache_max_ttl_seconds: int | None = Field(default=None, ge=1)
    # Legacy stored policy field; semantic serving is now a platform capability and customer choice.
    byok_semantic_serving_enabled: bool | None = None
    byok_playground_enabled: bool | None = None

    def restrict(self, platform: Settings) -> Settings:
        limits = self.model_dump(exclude_none=True, exclude={"byok_semantic_serving_enabled"})
        for name, value in limits.items():
            ceiling = getattr(platform, name)
            if name in ("byok_allowed_providers", "byok_allowed_models"):
                limits[name] = tuple(item for item in value if ceiling is None or item in ceiling)
            else:
                limits[name] = min(value, ceiling)
        return platform.model_copy(update=limits)
