"""Deployment attribution for final targets and individual attempts.

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("request_attempts", sa.Column("deployment_id", sa.Text(), nullable=True))
    op.add_column("request_logs", sa.Column("deployment_id", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("request_logs", "deployment_id")
    op.drop_column("request_attempts", "deployment_id")
