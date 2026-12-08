from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import APIKey, Tenant


class LimitsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def resource(self, scope: str, identity: UUID) -> Tenant | APIKey | None:
        if scope == "tenants":
            return await self.session.get(Tenant, identity)
        return await self.session.get(APIKey, identity)

    async def update(self, resource: Tenant | APIKey, values: dict[str, Any]) -> None:
        for name, value in values.items():
            setattr(resource, name, value)
        await self.session.flush()
