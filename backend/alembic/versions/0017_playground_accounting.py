"""Distinguish session-authorized accounting records from gateway keys."""

import sqlalchemy as sa

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "api_keys",
        sa.Column("is_internal", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.execute("UPDATE api_keys SET status = 'revoked' WHERE is_internal")
    op.drop_column("api_keys", "is_internal")
