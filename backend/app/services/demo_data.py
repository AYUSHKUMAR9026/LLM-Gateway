"""Seed a flagged tenant and content-free example usage in one transaction."""

from datetime import timedelta
from decimal import Decimal
from secrets import token_hex
from uuid import UUID, uuid4

from sqlalchemy.dialects.postgresql import insert

from app.core.errors import GatewayError
from app.db.models import APIKey, Tenant
from app.db.session import SessionFactory
from app.repositories.tenants import TenantRepository
from app.repositories.usage import UsageRepository
from app.schemas.admin import TenantCreate
from app.schemas.dashboard import current_hour
from app.services.baseline import BaselinePricing


async def seed_demo_data(
    sessions: SessionFactory, pricing: BaselinePricing, slug: str
) -> tuple[UUID, int]:
    data = TenantCreate(name="Demo gateway traffic", slug=slug)
    async with sessions.begin() as db:
        identity = await db.scalar(
            insert(Tenant)
            .values(name=data.name, slug=data.slug, is_demo=True)
            .on_conflict_do_nothing(index_elements=["slug"])
            .returning(Tenant.id)
        )
        if identity is None:
            existing = await TenantRepository(db).by_slug(data.slug)
            if existing is None or not existing.is_demo:
                raise GatewayError(409, "Slug belongs to a non-demo tenant.", "demo_slug_conflict")
            return existing.id, 0

        key = APIKey(
            tenant_id=identity,
            name="Synthetic usage",
            key_prefix=token_hex(4),
            key_hash=token_hex(32),
            status="revoked",
            revoked_at=current_hour(),
        )
        db.add(key)
        await db.flush()
        records = []
        end = current_hour()
        for slot in range(64):
            created = end - timedelta(hours=1 + slot % 12, minutes=slot // 12)
            prompt, completion = 200 + 20 * (slot % 7), 80 + 10 * (slot % 5)
            hit = slot % 5 == 0
            failed = slot % 17 == 16
            actual_cost = Decimal(prompt + completion) / 1_000_000
            records.append(
                {
                    "id": uuid4(),
                    "tenant_id": identity,
                    "api_key_id": key.id,
                    "requested_model": "mock-echo",
                    "resolved_model": "mock-echo",
                    "provider": "cache" if hit else "mock",
                    "status": "error" if failed else "success",
                    "error_type": "demo_timeout" if failed else None,
                    "http_status": 504 if failed else 200,
                    "prompt_tokens": 0 if hit else prompt,
                    "completion_tokens": 0 if hit else completion,
                    "total_tokens": 0 if hit else prompt + completion,
                    "usage_estimated": False,
                    "input_price_per_million": 1,
                    "output_price_per_million": 1,
                    "cost": Decimal(0) if hit else actual_cost,
                    "baseline_snapshotted": True,
                    "baseline_cost": pricing.cost(None, prompt, completion),
                    "latency_ms": 12 if hit else 45 + slot * 2,
                    "stream": False,
                    "cache_status": "hit_exact" if hit else "miss",
                    "saved_cost": actual_cost if hit else None,
                    "quality_verdict": "reject" if failed else "accept",
                    "created_at": created,
                }
            )
        await UsageRepository(db).insert(records)
        return identity, len(records)
