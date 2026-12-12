from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI

from app.api import (
    admin,
    cache_admin,
    cache_invalidation,
    chat,
    health,
    limits_admin,
    models,
    quality_admin,
    routing_admin,
)
from app.core.auth import authenticate
from app.core.body_limit import BodyLimitMiddleware
from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.request_id import RequestIDMiddleware
from app.db.session import Database
from app.providers.registry import build_providers
from app.registry.models import ModelRegistry
from app.services.auth import Authenticator
from app.services.cache import CacheService
from app.services.gateway import Gateway
from app.services.invalidation import AuthInvalidation
from app.services.limits import LimitService
from app.services.redis_metrics import RedisMetrics, RedisMetricsMiddleware
from app.services.redis_runtime import RedisRuntime
from app.services.usage_logger import UsageLogger


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        config = settings or Settings()
        configure_logging(config)
        registry = ModelRegistry.load(config.models_path, config.fallback_max_chain_length)
        database = Database(config)
        writer = UsageLogger(database.sessions, config)
        writer.start()
        metrics = RedisMetrics()
        model_aliases: dict[str, str] = {}
        for model in registry.models:
            for deployment in model.routes():
                model_aliases.setdefault(
                    f"{deployment.provider}/{deployment.upstream_model}", model.name
                )
        cache = CacheService(database.sessions, config, metrics, model_aliases=model_aliases)
        await cache.start()
        redis = RedisRuntime(config, metrics)
        if await redis.ready():
            await redis.prewarm()
        background_redis = RedisRuntime(
            config.model_copy(update={"redis_pool_size": config.redis_background_pool_size}),
            metrics,
        )
        async with httpx.AsyncClient(
            limits=httpx.Limits(
                max_connections=config.http_max_connections,
                max_keepalive_connections=config.http_max_keepalive_connections,
            )
        ) as client:
            app.state.settings = config
            app.state.redis = redis
            app.state.redis_metrics = metrics
            app.state.database = database
            app.state.usage_logger = writer
            app.state.authenticator = Authenticator(database.sessions, config, writer)
            invalidation = AuthInvalidation(background_redis, app.state.authenticator)
            invalidation.start()
            app.state.invalidation = invalidation
            app.state.http_client = client
            app.state.gateway = Gateway(registry, build_providers(config, client, registry), config)
            app.state.cache = cache
            app.state.gateway.cache = cache
            limits = LimitService(redis, database.sessions, config, registry)
            limits.background = background_redis
            limits.writer = writer
            await limits.start()
            app.state.limits = limits
            app.state.gateway.limits = limits
            writer.quality.judge = app.state.gateway.monitor_judge
            try:
                yield
            finally:
                await cache.close()
                await limits.close()
                await invalidation.close()
                await writer.close()
                await redis.close()
                await background_redis.close()
                await database.close()

    app = FastAPI(title="LLM Gateway", version="0.2.0", lifespan=lifespan)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(RequestIDMiddleware)
    app.add_middleware(RedisMetricsMiddleware)
    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(admin.router)
    app.include_router(routing_admin.router)
    app.include_router(quality_admin.router)
    app.include_router(cache_admin.router)
    app.include_router(cache_invalidation.admin_router)
    app.include_router(cache_invalidation.tenant_router)
    app.include_router(limits_admin.router)
    for router in (chat.router, models.router):
        app.include_router(router, prefix="/v1", dependencies=[Depends(authenticate)])
    return app


app = create_app()
