import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI

from app import __version__
from app.api import (
    admin,
    admin_auth,
    admin_customers,
    cache_admin,
    cache_invalidation,
    chat,
    customer_auth,
    customer_providers,
    customer_workspace,
    dashboard,
    health,
    limits_admin,
    models,
    quality_admin,
    routing_admin,
)
from app.core.admin_audit import AdminAuditMiddleware
from app.core.auth import authenticate
from app.core.body_limit import BodyLimitMiddleware
from app.core.config import Settings
from app.core.errors import ErrorEnvelope, register_error_handlers
from app.core.logging import configure_logging
from app.core.request_id import RequestIDMiddleware
from app.db.session import Database
from app.observability.context import METRICS
from app.observability.metrics import Metrics
from app.observability.middleware import MetricsMiddleware, bind_http
from app.observability.observer import Observer
from app.observability.runtime import Runtime
from app.providers.registry import build_providers
from app.quality.evaluator import EVALUATOR_VERSION
from app.registry.models import ModelRegistry
from app.routing.features import CONFIG
from app.services.admin_auth import AdminAuth
from app.services.auth import Authenticator
from app.services.baseline import BaselinePricing
from app.services.cache import CacheService
from app.services.calibration import CALIBRATION
from app.services.customer_auth import CustomerAuth
from app.services.freshness import FreshnessClassifier
from app.services.gateway import Gateway
from app.services.health import InMemoryHealthStore
from app.services.invalidation import AuthInvalidation
from app.services.limits import LimitService
from app.services.redis_metrics import RedisMetrics, RedisMetricsMiddleware
from app.services.redis_runtime import RedisRuntime
from app.services.rollups import RollupJob
from app.services.usage_logger import UsageLogger


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        config = settings or Settings()
        configure_logging(config)
        registry = ModelRegistry.load(config.models_path, config.fallback_max_chain_length)
        prometheus = Metrics(config.metrics_enabled, series_budget=config.metrics_series_budget)
        metrics_context = METRICS.set(prometheus if prometheus.enabled else None)
        observer = Observer(
            prometheus,
            [m.name for m in registry.models],
            [
                (d.provider, m.name, d.id)
                for m in registry.models
                if m.enabled
                for d in m.routes()
                if d.enabled
            ],
        )
        app.state.prometheus = prometheus
        app.state.observer = observer
        app.state.metrics_endpoints = {
            "/v1/chat/completions",
            "/v1/models",
            "/healthz",
            "/readyz",
            "other",
        }
        app.state.http_metrics = bind_http(prometheus, app.state.metrics_endpoints)
        app.state.http_inflight = prometheus.bind("http_inflight")
        runtime = Runtime(prometheus, config)
        prometheus.bind(
            "build_info",
            __version__,
            os.getenv("GIT_SHA", "unknown"),
            CONFIG.router_version,
            EVALUATOR_VERSION,
            CONFIG.feature_version + "," + FreshnessClassifier().version,
            config.cache_embedding_model,
            str(CALIBRATION.get("dataset_sha256", "uncalibrated")),
        ).set(1)
        database = Database(config)
        if prometheus.enabled and config.metrics_tenant_label:
            await observer.select_tenants(database, config.metrics_tenant_label_max)
        writer = UsageLogger(database.sessions, config, BaselinePricing(registry))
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
            app.state.admin_auth = AdminAuth(database.sessions, config, background_redis)
            app.state.customer_auth = CustomerAuth(database.sessions, config, background_redis)
            app.state.usage_logger = writer
            app.state.authenticator = Authenticator(database.sessions, config, writer)
            invalidation = AuthInvalidation(background_redis, app.state.authenticator)
            invalidation.start()
            app.state.invalidation = invalidation
            app.state.http_client = client
            app.state.gateway = Gateway(registry, build_providers(config, client, registry), config)
            app.state.byok_health = InMemoryHealthStore(
                config.health.model_copy(
                    update={
                        "consecutive_failures": 1,
                        "cooldown_seconds": 120,
                        "max_cooldown_seconds": 600,
                    }
                )
            )
            app.state.cache = cache
            app.state.gateway.cache = cache
            limits = LimitService(redis, database.sessions, config, registry)
            limits.background = background_redis
            limits.writer = writer
            await limits.start()
            app.state.limits = limits
            app.state.gateway.limits = limits
            writer.quality.judge = app.state.gateway.monitor_judge
            await runtime.start()
            sampling = asyncio.create_task(observer.run(app.state)) if prometheus.enabled else None
            rollup_interval = config.dashboard_rollup_interval_seconds
            rollups = (
                asyncio.create_task(
                    RollupJob(database.sessions, registry).run(rollup_interval),
                    name="dashboard-rollups",
                )
                if rollup_interval
                else None
            )
            try:
                yield
            finally:
                if rollups is not None:
                    rollups.cancel()
                    await asyncio.gather(rollups, return_exceptions=True)
                if sampling is not None:
                    sampling.cancel()
                    await asyncio.gather(sampling, return_exceptions=True)
                await runtime.close()
                await cache.close()
                await limits.close()
                await invalidation.close()
                await writer.close()
                await redis.close()
                await background_redis.close()
                await database.close()
                METRICS.reset(metrics_context)

    app = FastAPI(
        title="LLM Gateway",
        version=__version__,
        lifespan=lifespan,
        responses={
            **{code: {"model": ErrorEnvelope} for code in (400, 401, 403, 404, 429, 500, 503)},
            # Python 3.13 changed the standard-library reason phrase for HTTP 422.
            422: {"model": ErrorEnvelope, "description": "Unprocessable Entity"},
        },
    )
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(AdminAuditMiddleware)
    app.add_middleware(RequestIDMiddleware)
    app.add_middleware(RedisMetricsMiddleware)
    app.add_middleware(MetricsMiddleware)
    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(admin.router)
    app.include_router(admin_auth.router)
    app.include_router(admin_customers.router)
    app.include_router(customer_auth.router)
    app.include_router(customer_providers.router)
    app.include_router(customer_workspace.router)
    app.include_router(dashboard.router)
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
