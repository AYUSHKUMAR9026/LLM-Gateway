"""Persist demo classification, baseline snapshots and rollup completion."""

import sqlalchemy as sa

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def queue_existing_hours() -> None:
    op.execute("""
        INSERT INTO rollup_dirty_hours(hour)
        SELECT DISTINCT hour FROM usage_rollups_hourly
        ON CONFLICT DO NOTHING
    """)


def upgrade() -> None:
    op.add_column(
        "tenants", sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column("request_logs", sa.Column("baseline_cost", sa.Numeric(28, 8)))
    op.add_column(
        "request_logs",
        sa.Column("baseline_snapshotted", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    for name in ("baseline_snapshot_requests", "baseline_estimated_requests"):
        op.add_column(
            "usage_rollups_hourly",
            sa.Column(name, sa.BigInteger(), nullable=False, server_default="0"),
        )
    op.create_table(
        "dashboard_rollup_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("id = 1", name="dashboard_rollup_singleton"),
    )
    queue_existing_hours()


def downgrade() -> None:
    queue_existing_hours()
    op.drop_table("dashboard_rollup_state")
    op.drop_column("usage_rollups_hourly", "baseline_estimated_requests")
    op.drop_column("usage_rollups_hourly", "baseline_snapshot_requests")
    op.drop_column("request_logs", "baseline_snapshotted")
    op.drop_column("request_logs", "baseline_cost")
    op.drop_column("tenants", "is_demo")
