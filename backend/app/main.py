from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI

from app.api import chat, health, models
from app.core.auth import authenticate
from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.request_id import RequestIDMiddleware
from app.providers.registry import build_providers
from app.registry.models import ModelRegistry
from app.services.gateway import Gateway


def create_app(settings: Settings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        config = settings or Settings()
        configure_logging(config)
        registry = ModelRegistry.load(config.models_path)
        async with httpx.AsyncClient(
            limits=httpx.Limits(
                max_connections=config.http_max_connections,
                max_keepalive_connections=config.http_max_keepalive_connections,
            )
        ) as client:
            app.state.settings = config
            app.state.http_client = client
            app.state.gateway = Gateway(registry, build_providers(config, client))
            yield

    app = FastAPI(title="LLM Gateway", version="0.1.0", lifespan=lifespan)
    app.add_middleware(RequestIDMiddleware)
    register_error_handlers(app)
    app.include_router(health.router)
    for router in (chat.router, models.router):
        app.include_router(router, prefix="/v1", dependencies=[Depends(authenticate)])
    return app


app = create_app()
