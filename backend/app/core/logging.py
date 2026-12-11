import json
import logging
import re
from datetime import UTC, datetime

from app.core.config import Settings


class JsonFormatter(logging.Formatter):
    def __init__(self, secrets: list[str]) -> None:
        super().__init__()
        self.secrets = [secret for secret in secrets if secret]

    def format(self, record: logging.LogRecord) -> str:
        data = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "event": record.getMessage(),
        }
        for key in (
            "request_id",
            "method",
            "status",
            "duration_ms",
            "exception_type",
            "provider",
            "deployment_id",
            "from_state",
            "to_state",
            "reason",
            "fail_open",
            "tenant_id",
            "actor_type",
            "actor_id",
            "code",
            "kind",
            "threshold",
            "drift_units",
        ):
            if hasattr(record, key):
                data[key] = getattr(record, key)
        for field, value in data.items():
            if isinstance(value, str):
                value = re.sub(r"lgw_[A-Za-z0-9]{8}_[A-Za-z0-9_-]{32,}", "[REDACTED]", value)
                for secret in self.secrets:
                    value = value.replace(secret, "[REDACTED]")
                data[field] = value
        return json.dumps(data)


def configure_logging(settings: Settings) -> None:
    keys = [
        settings.admin_token,
        settings.key_hash_secret,
        settings.database_url,
        settings.redis_url,
        settings.openai_api_key,
        settings.groq_api_key,
        settings.gemini_api_key,
    ]
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter([key.get_secret_value() for key in keys if key]))
    logger = logging.getLogger("gateway")
    logger.handlers = [handler]
    logger.setLevel(settings.log_level.upper())
    logger.propagate = False
    # Library request logs can contain URLs or credentials; our request log uses a safe field list.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
