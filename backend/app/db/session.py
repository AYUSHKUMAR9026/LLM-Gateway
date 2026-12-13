from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.observability.context import inc
from app.observability.database import MeasuredPool
from app.services.redis_metrics import CURRENT


def count_query(*args: Any) -> None:
    current = CURRENT.get()
    if current is not None:
        current.database_queries += 1


class Database:
    def __init__(self, settings: Settings) -> None:
        self.engine = create_async_engine(
            settings.database_url.get_secret_value(),
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            pool_timeout=settings.db_pool_timeout,
            pool_pre_ping=True,
            poolclass=MeasuredPool,
            connect_args={
                "timeout": settings.db_connect_timeout,
                "command_timeout": settings.db_command_timeout,
                "server_settings": {"search_path": settings.db_schema, "timezone": "UTC"},
            },
        )
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        event.listen(self.engine.sync_engine, "before_cursor_execute", count_query)
        event.listen(
            self.engine.sync_engine, "handle_error", lambda context: inc("db_errors", "other")
        )

    async def ready(self) -> bool:
        try:
            async with self.sessions() as session:
                await session.execute(text("SELECT 1"))
            return True
        except Exception:
            return False

    async def close(self) -> None:
        await self.engine.dispose()


SessionFactory = async_sessionmaker[AsyncSession]
