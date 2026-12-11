"""Semantic shadow mode and persistent hypothetical outcomes."""

import sqlalchemy as sa

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("tenant_cache_mode", "tenants", type_="check")
    op.create_check_constraint(
        "tenant_cache_mode", "tenants", "cache_mode IN ('off','exact','semantic','semantic_shadow')"
    )
    op.add_column("request_logs", sa.Column("shadow_outcome", sa.Text()))
    op.add_column("request_logs", sa.Column("shadow_entry_id", sa.Uuid()))
    op.add_column("request_logs", sa.Column("shadow_saved_cost", sa.Numeric(18, 8)))


def downgrade() -> None:
    op.execute("UPDATE tenants SET cache_mode='off' WHERE cache_mode='semantic_shadow'")
    op.drop_constraint("tenant_cache_mode", "tenants", type_="check")
    op.create_check_constraint(
        "tenant_cache_mode", "tenants", "cache_mode IN ('off','exact','semantic')"
    )
    for column in ("shadow_saved_cost", "shadow_entry_id", "shadow_outcome"):
        op.drop_column("request_logs", column)
