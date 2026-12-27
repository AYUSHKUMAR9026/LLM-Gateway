"""Record adaptive routing and reasoning diagnostics."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "request_logs", sa.Column("execution_diagnostics", postgresql.JSONB(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("request_logs", "execution_diagnostics")
