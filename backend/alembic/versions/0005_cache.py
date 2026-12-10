"""Opt-in tenant cache configuration, semantic entries and saved-usage accounting."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op


class Vector384(sa.types.UserDefinedType[list[float]]):
    cache_ok = True

    def get_col_spec(self, **kw: object) -> str:
        return "public.vector(384)"


revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    op.execute("ALTER EXTENSION vector SET SCHEMA public")
    version = op.get_bind().scalar(
        sa.text("SELECT extversion FROM pg_extension WHERE extname='vector'")
    )
    if tuple(int(p) for p in version.split(".")[:3]) < (0, 8, 0):
        raise RuntimeError(
            "Phase 6 requires pgvector >= 0.8.0; upgrade the PostgreSQL image/extension"
        )
    for column in (
        sa.Column("cache_mode", sa.Text(), nullable=False, server_default="off"),
        sa.Column("cache_scope", sa.Text(), nullable=False, server_default="tenant"),
        sa.Column("cache_ttl_seconds", sa.Integer()),
        sa.Column("similarity_threshold", sa.Numeric(8, 6)),
    ):
        op.add_column("tenants", column)
    op.create_check_constraint(
        "tenant_cache_mode", "tenants", "cache_mode IN ('off','exact','semantic')"
    )
    op.create_check_constraint("tenant_cache_scope", "tenants", "cache_scope IN ('tenant','user')")
    op.create_check_constraint(
        "tenant_cache_ttl", "tenants", "cache_ttl_seconds BETWEEN 1 AND 31536000"
    )
    op.create_check_constraint(
        "tenant_cache_threshold", "tenants", "similarity_threshold BETWEEN 0.5 AND 1.0"
    )
    for name, kind in (
        ("cache_similarity", sa.Numeric(10, 8)),
        ("cache_entry_id", sa.Uuid()),
        ("cache_skip_reason", sa.Text()),
        ("saved_cost", sa.Numeric(18, 8)),
        ("saved_tokens", sa.BigInteger()),
    ):
        op.add_column("request_logs", sa.Column(name, kind))
    op.create_table(
        "cache_entries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("scope_key", sa.Text(), nullable=False, server_default=""),
        *[
            sa.Column(name, sa.Text(), nullable=False)
            for name in (
                "model_alias",
                "context_fingerprint",
                "request_hash",
                "embedding_model",
                "original_provider",
                "original_model",
            )
        ],
        sa.Column("embedding_dimension", sa.Integer(), nullable=False, server_default="384"),
        sa.Column("embedding", Vector384(), nullable=False),
        sa.Column("response", JSONB(), nullable=False),
        sa.Column("prompt_tokens", sa.BigInteger(), nullable=False),
        sa.Column("completion_tokens", sa.BigInteger(), nullable=False),
        sa.Column("original_cost", sa.Numeric(18, 8), nullable=False),
        sa.Column("original_deployment", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hit_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("last_hit_at", sa.DateTime(timezone=True)),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("source_request_id", sa.Uuid(), nullable=False),
        sa.UniqueConstraint("tenant_id", "scope_key", "request_hash", name="uq_cache_request"),
        sa.CheckConstraint("embedding_dimension = 384", name="cache_dimension"),
    )
    op.create_index(
        "ix_cache_context", "cache_entries", ["tenant_id", "model_alias", "context_fingerprint"]
    )
    op.create_index("ix_cache_expiry", "cache_entries", ["expires_at"])
    op.create_index(
        "ix_cache_embedding",
        "cache_entries",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "public.vector_cosine_ops"},
    )


def downgrade() -> None:
    op.drop_table("cache_entries")
    for name in (
        "cache_similarity",
        "cache_entry_id",
        "cache_skip_reason",
        "saved_cost",
        "saved_tokens",
    ):
        op.drop_column("request_logs", name)
    for name in (
        "tenant_cache_threshold",
        "tenant_cache_ttl",
        "tenant_cache_scope",
        "tenant_cache_mode",
    ):
        op.drop_constraint(name, "tenants", type_="check")
    for name in ("similarity_threshold", "cache_ttl_seconds", "cache_scope", "cache_mode"):
        op.drop_column("tenants", name)
