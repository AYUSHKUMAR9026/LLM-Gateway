from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import APIKey, Tenant


class KeyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def lookup(self, prefix: str) -> tuple[APIKey, Tenant] | None:
        row = (
            await self.session.execute(
                select(APIKey, Tenant).join(Tenant).where(APIKey.key_prefix == prefix)
            )
        ).one_or_none()
        return (row[0], row[1]) if row else None

    async def create(
        self,
        tenant_id: UUID,
        name: str,
        prefix: str,
        digest: str,
        expires_at: datetime | None = None,
    ) -> APIKey:
        key = APIKey(
            tenant_id=tenant_id,
            name=name,
            key_prefix=prefix,
            key_hash=digest,
            expires_at=expires_at,
        )
        self.session.add(key)
        await self.session.flush()
        return key

    async def page(self, tenant_id: UUID, offset: int, limit: int) -> tuple[list[APIKey], int]:
        query = select(APIKey).where(APIKey.tenant_id == tenant_id, APIKey.is_internal.is_(False))
        total = await self.session.scalar(select(func.count()).select_from(query.subquery()))
        rows = await self.session.scalars(
            query.order_by(APIKey.created_at, APIKey.id).offset(offset).limit(limit)
        )
        return list(rows), total or 0

    async def revoke(self, key_id: UUID) -> APIKey | None:
        key = await self.session.get(APIKey, key_id)
        if key and key.status != "revoked":
            key.status = "revoked"
            key.revoked_at = datetime.now(UTC)
            await self.session.flush()
        return key

    async def touch(self, key_ids: list[UUID], interval: float) -> None:
        now = datetime.now(UTC)
        await self.session.execute(
            update(APIKey)
            .where(
                APIKey.id.in_(key_ids),
                or_(
                    APIKey.last_used_at.is_(None),
                    APIKey.last_used_at <= now - timedelta(seconds=interval),
                ),
            )
            .values(last_used_at=now)
        )
