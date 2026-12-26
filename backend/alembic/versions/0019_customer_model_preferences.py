"""Store customer model preferences separately from the operator registry."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenants", sa.Column("byok_default_model", sa.Text(), nullable=True))
    op.add_column("tenants", sa.Column("byok_fallback_models", ARRAY(sa.Text()), nullable=True))
    op.add_column("tenants", sa.Column("byok_policy", JSONB(), nullable=False, server_default="{}"))


def downgrade() -> None:
    op.drop_column("tenants", "byok_policy")
    op.drop_column("tenants", "byok_fallback_models")
    op.drop_column("tenants", "byok_default_model")
