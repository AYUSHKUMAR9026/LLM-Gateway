"""Rate limits and monthly budgets.

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("tenants", "api_keys"):
        for name in ("rpm_limit", "tpm_limit"):
            op.add_column(table, sa.Column(name, sa.BigInteger(), nullable=True))
            op.create_check_constraint(f"{table}_{name}", table, f"{name} >= 0")
    op.add_column("tenants", sa.Column("monthly_budget", sa.Numeric(18, 8), nullable=True))
    op.add_column(
        "tenants", sa.Column("budget_enforcement", sa.Text(), server_default="soft", nullable=False)
    )
    op.add_column(
        "tenants",
        sa.Column(
            "budget_warn_thresholds", ARRAY(sa.Integer()), server_default="{80,95}", nullable=False
        ),
    )
    op.create_check_constraint("tenant_budget_nonnegative", "tenants", "monthly_budget >= 0")
    op.create_check_constraint(
        "tenant_budget_enforcement", "tenants", "budget_enforcement IN ('soft','hard')"
    )
    op.create_table(
        "budget_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("threshold_percent", sa.Integer(), nullable=True),
        sa.Column("spend_at_event", sa.Numeric(18, 8), nullable=False),
        sa.Column("budget_at_event", sa.Numeric(18, 8), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "period_start",
            "kind",
            "threshold_percent",
            name="uq_budget_event",
            postgresql_nulls_not_distinct=True,
        ),
        sa.CheckConstraint(
            "kind IN ('warning','exceeded','hard_block_started','reset','reconciled_adjustment')",
            name="budget_event_kind",
        ),
    )
    op.create_index("ix_budget_events_tenant_id", "budget_events", ["tenant_id"])


def downgrade() -> None:
    op.drop_table("budget_events")
    op.drop_constraint("tenant_budget_enforcement", "tenants")
    op.drop_constraint("tenant_budget_nonnegative", "tenants")
    for name in ("budget_warn_thresholds", "budget_enforcement", "monthly_budget"):
        op.drop_column("tenants", name)
    for table in ("api_keys", "tenants"):
        for name in ("tpm_limit", "rpm_limit"):
            op.drop_constraint(f"{table}_{name}", table)
            op.drop_column(table, name)
