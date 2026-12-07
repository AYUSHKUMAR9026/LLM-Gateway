from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[3] / ".env", extra="ignore"
    )

    gateway_api_key: SecretStr = Field(default=SecretStr("local-dev-key"), min_length=1)
    models_path: Path = Path(__file__).resolve().parents[2] / "models.yaml"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    openai_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    groq_base_url: str = "https://api.groq.com/openai/v1"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    openai_connect_timeout: float = Field(default=5, gt=0)
    openai_read_timeout: float = Field(default=60, gt=0)
    groq_connect_timeout: float = Field(default=5, gt=0)
    groq_read_timeout: float = Field(default=60, gt=0)
    gemini_connect_timeout: float = Field(default=5, gt=0)
    gemini_read_timeout: float = Field(default=60, gt=0)
    http_max_connections: int = Field(default=100, gt=0)
    http_max_keepalive_connections: int = Field(default=20, ge=0)
    mock_latency_ms: float = Field(default=0, ge=0)
