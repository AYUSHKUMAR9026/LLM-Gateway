from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.services.calibration import CALIBRATION
from app.services.health import HealthConfig


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[3] / ".env",
        extra="ignore",
        env_nested_delimiter="__",
        hide_input_in_errors=True,
    )

    app_env: Literal["dev", "test", "production"] = "dev"
    metrics_enabled: bool = True
    metrics_mode: Literal["separate_port", "route"] = "separate_port"
    metrics_port: int = Field(default=9100, ge=0, le=65535)
    metrics_token: SecretStr | None = None
    metrics_tenant_label: bool = False
    metrics_tenant_label_max: int = Field(default=50, ge=1, le=500)
    metrics_series_budget: int = Field(default=50000, ge=100)
    server_timing_enabled: bool = False
    access_log_sample_rate: float = Field(default=1, ge=0, le=1)
    admin_token: SecretStr = SecretStr("dev-admin-token")
    admin_session_idle_seconds: int = Field(default=1800, ge=60, le=86400)
    admin_session_lifetime_seconds: int = Field(default=43200, ge=60, le=2592000)
    admin_login_per_ip: int = Field(default=30, ge=1, le=1000)
    admin_login_per_username: int = Field(default=10, ge=1, le=1000)
    customer_registration_enabled: bool = False
    customer_origin: str = "http://localhost:3100"
    customer_session_seconds: int = Field(default=43200, ge=60, le=2592000)
    customer_email_directory: Path | None = None
    customer_smtp_host: str | None = None
    customer_smtp_port: int = Field(default=587, ge=1, le=65535)
    customer_smtp_username: str | None = None
    customer_smtp_password: SecretStr | None = None
    customer_email_sender: str = "gateway@localhost"
    byok_enabled: bool = False
    byok_key_version: int = Field(default=1, ge=1)
    byok_encryption_keys: SecretStr | None = None
    byok_mock_enabled: bool = False
    byok_max_connections: int = Field(default=5, ge=1, le=50)
    byok_max_api_keys: int = Field(default=10, ge=1, le=100)
    byok_max_rpm: int = Field(default=60, ge=1)
    byok_max_tpm: int = Field(default=60000, ge=1)
    byok_max_concurrent: int = Field(default=5, ge=1, le=100)
    byok_playground_enabled: bool = True
    byok_allowed_providers: tuple[Literal["openai", "gemini", "groq"], ...] = (
        "openai",
        "gemini",
        "groq",
    )
    byok_allowed_models: tuple[str, ...] | None = None
    key_hash_secret: SecretStr = SecretStr("dev-key-hash-secret")
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://gateway:gateway-dev-password@127.0.0.1:55432/gateway"
    )
    db_schema: str = Field(default="public", pattern=r"^[a-z_][a-z0-9_]*$")
    db_pool_size: int = Field(default=10, gt=0)
    db_max_overflow: int = Field(default=10, ge=0)
    db_pool_timeout: float = Field(default=5, gt=0)
    db_connect_timeout: float = Field(default=5, gt=0)
    db_command_timeout: float = Field(default=10, gt=0)
    auth_cache_ttl: float = Field(default=10, ge=0)
    auth_cache_max_entries: int = Field(default=10000, gt=0)
    key_last_used_interval: float = Field(default=60, gt=0)
    max_body_bytes: int = Field(default=1048576, gt=0)
    log_request_bodies: bool = False
    usage_logging_enabled: bool = True
    usage_queue_size: int = Field(default=10000, gt=0)
    dashboard_rollup_interval_seconds: int = Field(default=0, ge=0)
    usage_batch_size: int = Field(default=100, gt=0)
    usage_flush_interval: float = Field(default=0.2, gt=0)
    usage_shutdown_timeout: float = Field(default=10, gt=0)
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:56379/0")
    redis_prefix: str = Field(default="lgw", pattern=r"^[A-Za-z0-9:_-]+$")
    redis_pool_size: int = Field(default=100, gt=0)
    redis_prewarm_connections: int = Field(default=40, ge=0)
    redis_reconcile_queue_size: int = Field(default=10000, gt=0)
    redis_background_pool_size: int = Field(default=4, gt=0)
    redis_command_timeout: float = Field(default=0.025, gt=0)
    redis_connect_timeout: float = Field(default=0.025, gt=0)
    redis_fail_open: bool = True
    redis_error_threshold: int = Field(default=3, gt=0)
    redis_cooldown_seconds: float = Field(default=1, gt=0)
    default_rpm: int = Field(default=0, ge=0)
    default_tpm: int = Field(default=0, ge=0)
    rate_burst_multiplier: int = Field(default=1, ge=1)
    default_rpm_burst: int | None = Field(default=None, gt=0)
    default_tpm_burst: int | None = Field(default=None, gt=0)
    reservation_default_max_tokens: int = Field(default=1024, gt=0)
    reservation_ttl_seconds: int = Field(default=120, gt=0)
    reservation_reaper_interval: float = Field(default=10, gt=0)
    budget_reconcile_interval: float = Field(default=3600, gt=0)
    budget_drift_tolerance: int = Field(default=100, ge=0)
    budget_header_enabled: bool = True
    rejected_log_per_key_minute: int = Field(default=10, ge=0)
    cache_generation_refresh_seconds: float = Field(default=5, gt=0, le=60)
    cache_generation_pubsub: bool = True
    cache_semi_volatile_ttl_seconds: int = Field(default=3600, ge=1, le=31536000)
    cache_max_ttl_seconds: int = Field(default=31536000, ge=1, le=31536000)
    cache_freshness_year_window: int = Field(default=1, ge=0, le=10)
    cache_invalidation_rpm: int = Field(default=10, ge=1)
    cache_cleanup_timeout_seconds: float = Field(default=1, gt=0)
    byok_semantic_serving_enabled: bool = False
    cache_default_mode: Literal["off", "exact", "semantic", "semantic_shadow"] = "off"
    cache_redis_url: SecretStr = SecretStr("redis://127.0.0.1:56380/0")
    cache_redis_prefix: str = Field(default="cache", pattern=r"^[A-Za-z0-9:_-]+$")
    cache_command_timeout: float = Field(default=0.025, gt=0)
    cache_error_threshold: int = Field(default=3, gt=0)
    cache_cooldown_seconds: float = Field(default=1, gt=0)
    cache_max_temperature: float = Field(default=0.2, ge=0, le=2)
    cache_max_entry_bytes: int = Field(default=262144, gt=0)
    cache_default_ttl_seconds: int = Field(default=86400, ge=1, le=31536000)
    cache_similarity_threshold: float = Field(
        default=float(CALIBRATION["accept_threshold"]), ge=0.5, le=1
    )
    cache_candidate_threshold: float = Field(
        default=float(CALIBRATION["candidate_threshold"]), ge=0.5, le=1
    )
    cache_match_guard_disabled: tuple[str, ...] = ()
    cache_match_guard_profile: Literal["strict", "numeric_only"] = "strict"
    cache_match_guard_overlap: float = Field(default=0.15, ge=0, le=1)
    cache_verifier_enabled: bool = False
    cache_verifier_model_path: Path = Path("/opt/models/semantic-verifier")
    cache_verifier_threshold: float = 0
    cache_verifier_timeout_ms: float = Field(default=20, gt=0)
    cache_verifier_workers: int = Field(default=1, ge=1, le=32)
    cache_verifier_queue_size: int = Field(default=8, ge=1)
    cache_lookup_timeout_ms: float = Field(default=150, gt=0)
    cache_semantic_max_wait_ms: float = Field(default=120, gt=0)
    cache_semantic_vector_timeout_ms: float = Field(default=50, gt=0)
    cache_semantic_guard_failures: int = Field(default=8, gt=0)
    cache_semantic_guard_window_ms: float = Field(default=1000, gt=0)
    cache_semantic_guard_cooldown_ms: float = Field(default=100, gt=0)
    cache_semantic_guard_max_ms: float = Field(default=1600, gt=0)
    cache_semantic_guard_probes: int = Field(default=1, gt=0)
    cache_semantic_guard_backoff_factor: float = Field(default=1, ge=1, le=4)
    cache_semantic_guard_count_timeouts: bool = False
    cache_embedding_estimator_window: int = Field(default=9, ge=1, le=101)
    cache_embedding_estimator_alpha: float = Field(default=0.5, gt=0, le=1)
    cache_embedding_outlier_factor: float = Field(default=3, ge=1)
    cache_embedding_initial_service_ms: float = Field(default=10, gt=0)
    cache_embedding_probe_interval_ms: float = Field(default=25, gt=0)
    cache_writer_queue_size: int = Field(default=10000, gt=0)
    cache_writer_batch_size: int = Field(default=50, gt=0)
    cache_shutdown_timeout: float = Field(default=10, gt=0)
    cache_cleanup_interval: float = Field(default=60, gt=0)
    cache_cleanup_batch_size: int = Field(default=500, gt=0)
    cache_max_entries_per_tenant: int = Field(default=10000, gt=0)
    cache_hnsw_ef_search: int = Field(default=200, ge=1, le=1000)
    cache_hnsw_max_scan_tuples: int = Field(default=100000, gt=0)
    cache_db_pool_size: int = Field(default=20, ge=1, le=128)
    cache_embedder: Literal["sentence-transformers", "fake"] = "sentence-transformers"
    cache_embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    cache_model_path: Path = Path("/opt/models/all-MiniLM-L6-v2")
    cache_embedding_workers: int | None = Field(default=None, ge=1, le=32)
    cache_embedding_intraop_threads: int = Field(default=1, ge=1, le=32)
    cache_embedding_interop_threads: int = Field(default=1, ge=1, le=32)
    cache_embed_batch_window_ms: float = Field(default=3, ge=0)
    cache_embed_batch_max: int = Field(default=8, ge=1, le=64)
    cache_embedding_queue_size: int = Field(default=64, gt=0)
    cache_embedding_lru_size: int = Field(default=1024, ge=0)
    cache_embedding_max_characters: int = Field(default=8192, gt=0)
    cache_stream_chunk_characters: int = Field(default=64, gt=0)

    @model_validator(mode="after")
    def secure_settings(self) -> "Settings":
        admin = self.admin_token.get_secret_value()
        key_hash = self.key_hash_secret.get_secret_value()
        if self.byok_enabled or self.byok_encryption_keys is not None:
            from app.services.credential_encryption import CredentialEncryption

            CredentialEncryption.from_settings(self)
        if self.app_env != "dev":
            for value in (admin, key_hash):
                if len(value) < 32:
                    raise ValueError(
                        "Outside dev, ADMIN_TOKEN and KEY_HASH_SECRET must be strong secrets"
                    )
        if self.app_env == "production":
            if self.byok_mock_enabled:
                raise ValueError("Mock BYOK connections are disabled in production")
            if self.customer_email_directory is not None:
                raise ValueError("Development email delivery is unavailable in production")
            if self.customer_registration_enabled and (
                not self.customer_smtp_host or not self.customer_origin.startswith("https://")
            ):
                raise ValueError("Customer registration requires SMTP and an HTTPS customer origin")
            if self.customer_registration_enabled and not self.byok_enabled:
                raise ValueError("Customer registration requires BYOK execution in production")
            if admin == key_hash or any(len(set(value)) < 8 for value in (admin, key_hash)):
                raise ValueError("Production requires distinct, randomly generated gateway secrets")
            if "gateway-dev-password" in self.database_url.get_secret_value():
                raise ValueError("Production requires non-development database credentials")
            if self.log_request_bodies:
                raise ValueError("Production request-body logging is disabled")
        return self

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
    retry_max_attempts_per_target: int = Field(default=3, ge=1, le=100)
    retry_base_delay_ms: float = Field(default=100, ge=0)
    retry_max_delay_ms: float = Field(default=2000, ge=0)
    retry_after_max_seconds: float = Field(default=30, ge=0)
    request_deadline_seconds: float = Field(default=60, gt=0)
    request_max_total_attempts: int = Field(default=8, ge=1)
    request_min_attempt_seconds: float = Field(default=0.01, gt=0)
    first_chunk_timeout_seconds: float = Field(default=10, gt=0)
    stream_idle_timeout_seconds: float = Field(default=30, gt=0)
    fallback_max_chain_length: int = Field(default=4, ge=1)
    health: HealthConfig = Field(default_factory=HealthConfig)
    mock_enabled: bool = True
    mock_latency_ms: float = Field(default=0, ge=0)
