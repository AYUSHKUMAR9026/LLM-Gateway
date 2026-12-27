"""Index verified semantic equivalence signatures, retaining existing cache rows."""

import sqlalchemy as sa

from alembic import context, op
from app.services.equivalence import equivalence_key

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cache_entries", sa.Column("equivalence_key", sa.String(64), nullable=True))
    op.create_index(
        "ix_cache_equivalence",
        "cache_entries",
        ["tenant_id", "scope_key", "model_alias", "context_fingerprint", "equivalence_key"],
    )
    if not context.is_offline_mode():
        connection = op.get_bind()
        last = None
        while True:
            rows = connection.execute(
                sa.text(
                    "SELECT id, source_text FROM cache_entries WHERE source_text IS NOT NULL "
                    "AND (CAST(:last AS uuid) IS NULL OR id > CAST(:last AS uuid)) "
                    "ORDER BY id LIMIT 500"
                ),
                {"last": str(last) if last else None},
            ).all()
            if not rows:
                break
            updates = [
                {"id": row.id, "key": key}
                for row in rows
                if (key := equivalence_key(row.source_text)) is not None
            ]
            if updates:
                connection.execute(
                    sa.text("UPDATE cache_entries SET equivalence_key = :key WHERE id = :id"),
                    updates,
                )
            last = rows[-1].id


def downgrade() -> None:
    op.drop_index("ix_cache_equivalence", table_name="cache_entries")
    op.drop_column("cache_entries", "equivalence_key")
