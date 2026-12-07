"""Request execution counts and atomic attempt trails.

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "request_logs", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0")
    )
    op.add_column(
        "request_logs",
        sa.Column("fallback_used", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "request_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("request_log_id", sa.Uuid(), sa.ForeignKey("request_logs.id"), nullable=False),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("upstream_model", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error_type", sa.Text(), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Numeric(18, 3), nullable=False),
        sa.Column("backoff_ms_before", sa.Numeric(18, 3), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("status IN ('success','error')", name="attempt_status"),
    )
    op.create_index("ix_attempts_request_log", "request_attempts", ["request_log_id"])


def downgrade() -> None:
    op.drop_table("request_attempts")
    op.drop_column("request_logs", "fallback_used")
    op.drop_column("request_logs", "attempts")
