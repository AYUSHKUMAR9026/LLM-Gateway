from typing import Any, cast
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Tenant


class TenantRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, tenant_id: UUID) -> Tenant | None:
        return await self.session.get(Tenant, tenant_id)

    async def by_slug(self, slug: str) -> Tenant | None:
        return cast(
            Tenant | None, await self.session.scalar(select(Tenant).where(Tenant.slug == slug))
        )

    async def ensure_demo(self) -> Tenant:
        await self.session.execute(
            insert(Tenant)
            .values(name="Demo", slug="demo", is_demo=True)
            .on_conflict_do_nothing(index_elements=["slug"])
        )
        tenant = await self.by_slug("demo")
        assert tenant is not None
        return tenant

    async def create(self, **values: Any) -> Tenant:
        tenant = Tenant(**values)
        self.session.add(tenant)
        await self.session.flush()
        return tenant

    async def page(
        self, offset: int, limit: int, *, status: str | None = None, search: str | None = None
    ) -> tuple[list[Tenant], int]:
        filters = []
        if status is not None:
            filters.append(Tenant.status == status)
        if search and (term := search.strip()):
            filters.append(
                func.concat(Tenant.name, " ", Tenant.slug).icontains(term, autoescape=True)
            )
        total = await self.session.scalar(select(func.count()).select_from(Tenant).where(*filters))
        rows = await self.session.scalars(
            select(Tenant)
            .where(*filters)
            .order_by(Tenant.created_at, Tenant.id)
            .offset(offset)
            .limit(limit)
        )
        return list(rows), total or 0

    async def update(self, tenant: Tenant, values: dict[str, Any]) -> Tenant:
        for field, value in values.items():
            setattr(tenant, field, value)
        await self.session.flush()
        await self.session.refresh(tenant)
        return tenant
