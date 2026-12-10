"""Retain source user text for deterministic semantic match checks."""

import sqlalchemy as sa

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cache_entries", sa.Column("source_text", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("cache_entries", "source_text")
