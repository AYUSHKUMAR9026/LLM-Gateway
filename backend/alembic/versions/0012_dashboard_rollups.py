"""Hourly dashboard aggregates, processed ledger and keyset indexes."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rollup_processed_logs", sa.Column("request_log_id", sa.Uuid(), primary_key=True)
    )
    op.create_table(
        "usage_rollups_hourly",
        sa.Column("hour", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        *(
            sa.Column(n, sa.Text(), primary_key=True)
            for n in (
                "model_alias",
                "resolved_model",
                "provider",
                "tier",
                "route_engine",
                "cache_status",
                "outcome",
                "cascade_outcome",
            )
        ),
        *(
            sa.Column(n, sa.BigInteger(), nullable=False)
            for n in (
                "requests",
                "prompt_tokens",
                "completion_tokens",
                "error_count",
                "quality_pass",
                "quality_evaluated",
                "cache_eligible",
                "cache_hits",
                "escalations",
            )
        ),
        *(
            sa.Column(n, sa.Numeric(28, 8), nullable=False)
            for n in ("cost", "saved_cost", "baseline_cost")
        ),
        sa.Column("latency_sum", sa.Numeric(28, 3), nullable=False),
        sa.Column("latency_buckets", ARRAY(sa.BigInteger()), nullable=False),
    )
    op.create_index("ix_logs_created_id", "request_logs", ["created_at", "id"])
    op.create_index("ix_logs_tenant_created_id", "request_logs", ["tenant_id", "created_at", "id"])


def downgrade() -> None:
    op.drop_index("ix_logs_tenant_created_id", "request_logs")
    op.drop_index("ix_logs_created_id", "request_logs")
    op.drop_table("usage_rollups_hourly")
    op.drop_table("rollup_processed_logs")
