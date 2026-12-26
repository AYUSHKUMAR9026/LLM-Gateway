"""Record session-authorized customer cache invalidation."""

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("invalidation_actor", "cache_invalidations", type_="check")
    op.create_check_constraint(
        "invalidation_actor",
        "cache_invalidations",
        "actor_type IN ('admin','tenant_key','customer')",
    )


def downgrade() -> None:
    op.execute("UPDATE cache_invalidations SET actor_type='tenant_key' WHERE actor_type='customer'")
    op.drop_constraint("invalidation_actor", "cache_invalidations", type_="check")
    op.create_check_constraint(
        "invalidation_actor", "cache_invalidations", "actor_type IN ('admin','tenant_key')"
    )
