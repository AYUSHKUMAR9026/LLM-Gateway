"""Record lookup and exact storage outcomes independently."""

import sqlalchemy as sa

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("request_logs", sa.Column("cache_lookup_reason", sa.Text(), nullable=True))
    op.add_column("request_logs", sa.Column("cache_write_status", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("request_logs", "cache_write_status")
    op.drop_column("request_logs", "cache_lookup_reason")
