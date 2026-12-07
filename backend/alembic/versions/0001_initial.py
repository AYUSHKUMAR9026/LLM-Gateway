"""Initial tenants, API keys and request accounting schema."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "tenants",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("slug", sa.String(100), nullable=False, unique=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("allowed_models", pg.ARRAY(sa.Text())),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("status IN ('active','suspended')", name="tenant_status"),
    )
    op.create_table(
        "api_keys",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("key_prefix", sa.String(8), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        *[
            sa.Column(name, sa.DateTime(timezone=True))
            for name in ("last_used_at", "revoked_at", "expires_at")
        ],
        sa.CheckConstraint("status IN ('active','revoked')", name="key_status"),
    )
    op.create_index("ix_api_keys_key_prefix", "api_keys", ["key_prefix"], unique=True)
    op.create_table(
        "request_logs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("api_key_id", sa.Uuid(), sa.ForeignKey("api_keys.id"), nullable=False),
        sa.Column("requested_model", sa.Text(), nullable=False),
        *[sa.Column(name, sa.Text()) for name in ("resolved_model", "provider", "upstream_model")],
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error_type", sa.Text()),
        sa.Column("http_status", sa.Integer(), nullable=False),
        *[
            sa.Column(name, sa.BigInteger(), nullable=False)
            for name in ("prompt_tokens", "completion_tokens", "total_tokens")
        ],
        sa.Column("usage_estimated", sa.Boolean(), nullable=False),
        *[
            sa.Column(name, sa.Numeric(24, 12), nullable=False)
            for name in ("input_price_per_million", "output_price_per_million")
        ],
        sa.Column("cost", sa.Numeric(18, 8), nullable=False),
        sa.Column("latency_ms", sa.Numeric(18, 3), nullable=False),
        sa.Column("time_to_first_token_ms", sa.Numeric(18, 3)),
        sa.Column("stream", sa.Boolean(), nullable=False),
        sa.Column("cache_status", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("request_body", pg.JSONB()),
        sa.Column("response_body", pg.JSONB()),
        sa.CheckConstraint("status IN ('success','error')", name="log_status"),
    )
    for name, columns in (
        ("ix_logs_tenant_created", ["tenant_id", "created_at"]),
        ("ix_logs_tenant_model_created", ["tenant_id", "resolved_model", "created_at"]),
        ("ix_logs_key_created", ["api_key_id", "created_at"]),
    ):
        op.create_index(name, "request_logs", columns)


def downgrade() -> None:
    op.drop_table("request_logs")
    op.drop_table("api_keys")
    op.drop_table("tenants")
    # The shared vector extension is deliberately preserved.
