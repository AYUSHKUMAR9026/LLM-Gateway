# Gateway configuration

Generated from backend settings and their nested health settings.
Environment variables use the names below. Nested fields use a double underscore.
Compose and deployment files can override these defaults.
See [deployment](production-deployment.md) and [security](security.md) for operator guidance.

| Environment variable | Type or choices | Default | Constraints |
| --- | --- | --- | --- |
| `ACCESS_LOG_SAMPLE_RATE` | number | `1` | >= 0, <= 1 |
| `ADMIN_LOGIN_PER_IP` | integer | `30` | >= 1, <= 1000 |
| `ADMIN_LOGIN_PER_USERNAME` | integer | `10` | >= 1, <= 1000 |
| `ADMIN_SESSION_IDLE_SECONDS` | integer | `1800` | >= 60, <= 86400 |
| `ADMIN_SESSION_LIFETIME_SECONDS` | integer | `43200` | >= 60, <= 2592000 |
| `ADMIN_TOKEN` | secret | `redacted` |  |
| `APP_ENV` | dev / test / production | `"dev"` |  |
| `AUTH_CACHE_MAX_ENTRIES` | integer | `10000` | > 0 |
| `AUTH_CACHE_TTL` | number | `10` | >= 0 |
| `BUDGET_DRIFT_TOLERANCE` | integer | `100` | >= 0 |
| `BUDGET_HEADER_ENABLED` | boolean | `true` |  |
| `BUDGET_RECONCILE_INTERVAL` | number | `3600` | > 0 |
| `BYOK_ALLOWED_MODELS` | array of string or null | `null` |  |
| `BYOK_ALLOWED_PROVIDERS` | array of openai / gemini / groq | `["openai", "gemini", "groq"]` |  |
| `BYOK_ENABLED` | boolean | `false` |  |
| `BYOK_ENCRYPTION_KEYS` | secret | `unset (secret)` |  |
| `BYOK_KEY_VERSION` | integer | `1` | >= 1 |
| `BYOK_MAX_API_KEYS` | integer | `10` | >= 1, <= 100 |
| `BYOK_MAX_CONCURRENT` | integer | `5` | >= 1, <= 100 |
| `BYOK_MAX_CONNECTIONS` | integer | `5` | >= 1, <= 50 |
| `BYOK_MAX_RPM` | integer | `60` | >= 1 |
| `BYOK_MAX_TPM` | integer | `60000` | >= 1 |
| `BYOK_MOCK_ENABLED` | boolean | `false` |  |
| `BYOK_PLAYGROUND_ENABLED` | boolean | `true` |  |
| `BYOK_SEMANTIC_SERVING_ENABLED` | boolean | `false` |  |
| `CACHE_CANDIDATE_THRESHOLD` | number | `0.8` | >= 0.5, <= 1 |
| `CACHE_CLEANUP_BATCH_SIZE` | integer | `500` | > 0 |
| `CACHE_CLEANUP_INTERVAL` | number | `60` | > 0 |
| `CACHE_CLEANUP_TIMEOUT_SECONDS` | number | `1` | > 0 |
| `CACHE_COMMAND_TIMEOUT` | number | `0.025` | > 0 |
| `CACHE_COOLDOWN_SECONDS` | number | `1` | > 0 |
| `CACHE_DB_POOL_SIZE` | integer | `20` | >= 1, <= 128 |
| `CACHE_DEFAULT_MODE` | off / exact / semantic / semantic_shadow | `"off"` |  |
| `CACHE_DEFAULT_TTL_SECONDS` | integer | `86400` | >= 1, <= 31536000 |
| `CACHE_EMBED_BATCH_MAX` | integer | `8` | >= 1, <= 64 |
| `CACHE_EMBED_BATCH_WINDOW_MS` | number | `3` | >= 0 |
| `CACHE_EMBEDDER` | sentence-transformers / fake | `"sentence-transformers"` |  |
| `CACHE_EMBEDDING_ESTIMATOR_ALPHA` | number | `0.5` | <= 1, > 0 |
| `CACHE_EMBEDDING_ESTIMATOR_WINDOW` | integer | `9` | >= 1, <= 101 |
| `CACHE_EMBEDDING_INITIAL_SERVICE_MS` | number | `10` | > 0 |
| `CACHE_EMBEDDING_INTEROP_THREADS` | integer | `1` | >= 1, <= 32 |
| `CACHE_EMBEDDING_INTRAOP_THREADS` | integer | `1` | >= 1, <= 32 |
| `CACHE_EMBEDDING_LRU_SIZE` | integer | `1024` | >= 0 |
| `CACHE_EMBEDDING_MAX_CHARACTERS` | integer | `8192` | > 0 |
| `CACHE_EMBEDDING_MODEL` | string | `"sentence-transformers/all-MiniLM-L6-v2"` |  |
| `CACHE_EMBEDDING_OUTLIER_FACTOR` | number | `3` | >= 1 |
| `CACHE_EMBEDDING_PROBE_INTERVAL_MS` | number | `25` | > 0 |
| `CACHE_EMBEDDING_QUEUE_SIZE` | integer | `64` | > 0 |
| `CACHE_EMBEDDING_WORKERS` | integer or null | `null` | >= 1, <= 32 |
| `CACHE_ERROR_THRESHOLD` | integer | `3` | > 0 |
| `CACHE_FRESHNESS_YEAR_WINDOW` | integer | `1` | >= 0, <= 10 |
| `CACHE_GENERATION_PUBSUB` | boolean | `true` |  |
| `CACHE_GENERATION_REFRESH_SECONDS` | number | `5` | <= 60, > 0 |
| `CACHE_HNSW_EF_SEARCH` | integer | `200` | >= 1, <= 1000 |
| `CACHE_HNSW_MAX_SCAN_TUPLES` | integer | `100000` | > 0 |
| `CACHE_INVALIDATION_RPM` | integer | `10` | >= 1 |
| `CACHE_LOOKUP_TIMEOUT_MS` | number | `150` | > 0 |
| `CACHE_MATCH_GUARD_DISABLED` | array of string | `[]` |  |
| `CACHE_MATCH_GUARD_OVERLAP` | number | `0.15` | >= 0, <= 1 |
| `CACHE_MATCH_GUARD_PROFILE` | strict / numeric_only | `"strict"` |  |
| `CACHE_MAX_ENTRIES_PER_TENANT` | integer | `10000` | > 0 |
| `CACHE_MAX_ENTRY_BYTES` | integer | `262144` | > 0 |
| `CACHE_MAX_TEMPERATURE` | number | `0.2` | >= 0, <= 2 |
| `CACHE_MAX_TTL_SECONDS` | integer | `31536000` | >= 1, <= 31536000 |
| `CACHE_MODEL_PATH` | string | `"/opt/models/all-MiniLM-L6-v2"` |  |
| `CACHE_REDIS_PREFIX` | string | `"cache"` | matches ^[A-Za-z0-9:_-]+$ |
| `CACHE_REDIS_URL` | secret | `redacted` |  |
| `CACHE_SEMANTIC_GUARD_BACKOFF_FACTOR` | number | `1` | >= 1, <= 4 |
| `CACHE_SEMANTIC_GUARD_COOLDOWN_MS` | number | `100` | > 0 |
| `CACHE_SEMANTIC_GUARD_COUNT_TIMEOUTS` | boolean | `false` |  |
| `CACHE_SEMANTIC_GUARD_FAILURES` | integer | `8` | > 0 |
| `CACHE_SEMANTIC_GUARD_MAX_MS` | number | `1600` | > 0 |
| `CACHE_SEMANTIC_GUARD_PROBES` | integer | `1` | > 0 |
| `CACHE_SEMANTIC_GUARD_WINDOW_MS` | number | `1000` | > 0 |
| `CACHE_SEMANTIC_MAX_WAIT_MS` | number | `120` | > 0 |
| `CACHE_SEMANTIC_VECTOR_TIMEOUT_MS` | number | `50` | > 0 |
| `CACHE_SEMI_VOLATILE_TTL_SECONDS` | integer | `3600` | >= 1, <= 31536000 |
| `CACHE_SHUTDOWN_TIMEOUT` | number | `10` | > 0 |
| `CACHE_SIMILARITY_THRESHOLD` | number | `0.95` | >= 0.5, <= 1 |
| `CACHE_STREAM_CHUNK_CHARACTERS` | integer | `64` | > 0 |
| `CACHE_VERIFIER_ENABLED` | boolean | `false` |  |
| `CACHE_VERIFIER_MODEL_PATH` | string | `"/opt/models/semantic-verifier"` |  |
| `CACHE_VERIFIER_QUEUE_SIZE` | integer | `8` | >= 1 |
| `CACHE_VERIFIER_THRESHOLD` | number | `0` |  |
| `CACHE_VERIFIER_TIMEOUT_MS` | number | `20` | > 0 |
| `CACHE_VERIFIER_WORKERS` | integer | `1` | >= 1, <= 32 |
| `CACHE_WRITER_BATCH_SIZE` | integer | `50` | > 0 |
| `CACHE_WRITER_QUEUE_SIZE` | integer | `10000` | > 0 |
| `CUSTOMER_EMAIL_DIRECTORY` | string or null | `null` |  |
| `CUSTOMER_EMAIL_SENDER` | string | `"gateway@localhost"` |  |
| `CUSTOMER_ORIGIN` | string | `"http://localhost:3100"` |  |
| `CUSTOMER_REGISTRATION_ENABLED` | boolean | `false` |  |
| `CUSTOMER_SESSION_SECONDS` | integer | `43200` | >= 60, <= 2592000 |
| `CUSTOMER_SMTP_HOST` | string or null | `null` |  |
| `CUSTOMER_SMTP_PASSWORD` | secret | `unset (secret)` |  |
| `CUSTOMER_SMTP_PORT` | integer | `587` | >= 1, <= 65535 |
| `CUSTOMER_SMTP_USERNAME` | string or null | `null` |  |
| `DASHBOARD_ROLLUP_INTERVAL_SECONDS` | integer | `0` | >= 0 |
| `DATABASE_URL` | secret | `redacted` |  |
| `DB_COMMAND_TIMEOUT` | number | `10` | > 0 |
| `DB_CONNECT_TIMEOUT` | number | `5` | > 0 |
| `DB_MAX_OVERFLOW` | integer | `10` | >= 0 |
| `DB_POOL_SIZE` | integer | `10` | > 0 |
| `DB_POOL_TIMEOUT` | number | `5` | > 0 |
| `DB_SCHEMA` | string | `"public"` | matches ^[a-z_][a-z0-9_]*$ |
| `DEFAULT_RPM` | integer | `0` | >= 0 |
| `DEFAULT_RPM_BURST` | integer or null | `null` | > 0 |
| `DEFAULT_TPM` | integer | `0` | >= 0 |
| `DEFAULT_TPM_BURST` | integer or null | `null` | > 0 |
| `FALLBACK_MAX_CHAIN_LENGTH` | integer | `4` | >= 1 |
| `FIRST_CHUNK_TIMEOUT_SECONDS` | number | `10` | > 0 |
| `GEMINI_API_KEY` | secret | `unset (secret)` |  |
| `GEMINI_BASE_URL` | string | `"https://generativelanguage.googleapis.com/v1beta/openai"` |  |
| `GEMINI_CONNECT_TIMEOUT` | number | `5` | > 0 |
| `GEMINI_READ_TIMEOUT` | number | `60` | > 0 |
| `GROQ_API_KEY` | secret | `unset (secret)` |  |
| `GROQ_BASE_URL` | string | `"https://api.groq.com/openai/v1"` |  |
| `GROQ_CONNECT_TIMEOUT` | number | `5` | > 0 |
| `GROQ_READ_TIMEOUT` | number | `60` | > 0 |
| `HEALTH__AUTH_COOLDOWN_SECONDS` | number | `300` | > 0 |
| `HEALTH__CONSECUTIVE_FAILURES` | integer | `3` | > 0 |
| `HEALTH__COOLDOWN_SECONDS` | number | `10` | > 0 |
| `HEALTH__ENABLED` | boolean | `true` |  |
| `HEALTH__EWMA_ALPHA` | number | `0.2` | <= 1, > 0 |
| `HEALTH__EXPLORATION_PROBABILITY` | number | `0.05` | >= 0, <= 1 |
| `HEALTH__FAILURE_RATE` | number | `0.5` | <= 1, > 0 |
| `HEALTH__HEALTHY_RESET_SECONDS` | number | `60` | > 0 |
| `HEALTH__LAST_RESORT_WAIT_SECONDS` | number | `0.1` | > 0 |
| `HEALTH__MAX_COOLDOWN_SECONDS` | number | `300` | > 0 |
| `HEALTH__MINIMUM_REQUESTS` | integer | `10` | > 0 |
| `HEALTH__PROBE_CONCURRENCY` | integer | `1` | > 0 |
| `HEALTH__PROBE_SUCCESSES` | integer | `2` | > 0 |
| `HEALTH__RATE_LIMIT_MAX_SECONDS` | number | `30` | > 0 |
| `HEALTH__RATE_LIMIT_SECONDS` | number | `1` | > 0 |
| `HEALTH__WINDOW_SIZE` | integer | `100` | > 0 |
| `HTTP_MAX_CONNECTIONS` | integer | `100` | > 0 |
| `HTTP_MAX_KEEPALIVE_CONNECTIONS` | integer | `20` | >= 0 |
| `KEY_HASH_SECRET` | secret | `redacted` |  |
| `KEY_LAST_USED_INTERVAL` | number | `60` | > 0 |
| `LOG_LEVEL` | DEBUG / INFO / WARNING / ERROR / CRITICAL | `"INFO"` |  |
| `LOG_REQUEST_BODIES` | boolean | `false` |  |
| `MAX_BODY_BYTES` | integer | `1048576` | > 0 |
| `METRICS_ENABLED` | boolean | `true` |  |
| `METRICS_MODE` | separate_port / route | `"separate_port"` |  |
| `METRICS_PORT` | integer | `9100` | >= 0, <= 65535 |
| `METRICS_SERIES_BUDGET` | integer | `50000` | >= 100 |
| `METRICS_TENANT_LABEL` | boolean | `false` |  |
| `METRICS_TENANT_LABEL_MAX` | integer | `50` | >= 1, <= 500 |
| `METRICS_TOKEN` | secret | `unset (secret)` |  |
| `MOCK_ENABLED` | boolean | `true` |  |
| `MOCK_LATENCY_MS` | number | `0` | >= 0 |
| `MODELS_PATH` | path | `backend/models.yaml (relative to the backend source)` |  |
| `OPENAI_API_KEY` | secret | `unset (secret)` |  |
| `OPENAI_BASE_URL` | string | `"https://api.openai.com/v1"` |  |
| `OPENAI_CONNECT_TIMEOUT` | number | `5` | > 0 |
| `OPENAI_READ_TIMEOUT` | number | `60` | > 0 |
| `RATE_BURST_MULTIPLIER` | integer | `1` | >= 1 |
| `REDIS_BACKGROUND_POOL_SIZE` | integer | `4` | > 0 |
| `REDIS_COMMAND_TIMEOUT` | number | `0.025` | > 0 |
| `REDIS_CONNECT_TIMEOUT` | number | `0.025` | > 0 |
| `REDIS_COOLDOWN_SECONDS` | number | `1` | > 0 |
| `REDIS_ERROR_THRESHOLD` | integer | `3` | > 0 |
| `REDIS_FAIL_OPEN` | boolean | `true` |  |
| `REDIS_POOL_SIZE` | integer | `100` | > 0 |
| `REDIS_PREFIX` | string | `"lgw"` | matches ^[A-Za-z0-9:_-]+$ |
| `REDIS_PREWARM_CONNECTIONS` | integer | `40` | >= 0 |
| `REDIS_RECONCILE_QUEUE_SIZE` | integer | `10000` | > 0 |
| `REDIS_URL` | secret | `redacted` |  |
| `REJECTED_LOG_PER_KEY_MINUTE` | integer | `10` | >= 0 |
| `REQUEST_DEADLINE_SECONDS` | number | `60` | > 0 |
| `REQUEST_MAX_TOTAL_ATTEMPTS` | integer | `8` | >= 1 |
| `REQUEST_MIN_ATTEMPT_SECONDS` | number | `0.01` | > 0 |
| `RESERVATION_DEFAULT_MAX_TOKENS` | integer | `1024` | > 0 |
| `RESERVATION_REAPER_INTERVAL` | number | `10` | > 0 |
| `RESERVATION_TTL_SECONDS` | integer | `120` | > 0 |
| `RETRY_AFTER_MAX_SECONDS` | number | `30` | >= 0 |
| `RETRY_BASE_DELAY_MS` | number | `100` | >= 0 |
| `RETRY_MAX_ATTEMPTS_PER_TARGET` | integer | `3` | >= 1, <= 100 |
| `RETRY_MAX_DELAY_MS` | number | `2000` | >= 0 |
| `SERVER_TIMING_ENABLED` | boolean | `false` |  |
| `STREAM_IDLE_TIMEOUT_SECONDS` | number | `30` | > 0 |
| `USAGE_BATCH_SIZE` | integer | `100` | > 0 |
| `USAGE_FLUSH_INTERVAL` | number | `0.2` | > 0 |
| `USAGE_LOGGING_ENABLED` | boolean | `true` |  |
| `USAGE_QUEUE_SIZE` | integer | `10000` | > 0 |
| `USAGE_SHUTDOWN_TIMEOUT` | number | `10` | > 0 |

Cross-field validation requires sufficiently long admin and key-hash secrets outside
development. The production profile also checks for distinct high-diversity secrets,
rejects development database credentials, and disables request-body logging.
