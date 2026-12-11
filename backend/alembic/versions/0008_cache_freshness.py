"""Cache generations, invalidation audit and freshness metadata."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("freshness_policy", sa.Text(), nullable=False, server_default="standard"),
    )
    op.add_column("tenants", sa.Column("cache_max_ttl_seconds", sa.Integer()))
    op.add_column(
        "tenants",
        sa.Column(
            "allow_self_service_invalidation",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )
    op.create_check_constraint(
        "tenant_freshness_policy", "tenants", "freshness_policy IN ('strict','standard','off')"
    )
    op.create_check_constraint(
        "tenant_cache_max_ttl", "tenants", "cache_max_ttl_seconds BETWEEN 1 AND 31536000"
    )
    for name in ("global", "tenant", "model"):
        op.add_column(
            "cache_entries",
            sa.Column("generation_" + name, sa.Integer(), nullable=False, server_default="0"),
        )
    op.add_column(
        "cache_entries",
        sa.Column("generation_tags", pg.JSONB(), nullable=False, server_default="{}"),
    )
    op.add_column(
        "cache_entries", sa.Column("tags", pg.ARRAY(sa.Text()), nullable=False, server_default="{}")
    )
    for name, default in (
        ("cache_version", "1"),
        ("freshness_class", "stable"),
        ("lexicon_version", "legacy"),
    ):
        op.add_column(
            "cache_entries", sa.Column(name, sa.Text(), nullable=False, server_default=default)
        )
    op.add_column("cache_entries", sa.Column("ttl_seconds_used", sa.Integer()))
    op.create_index(
        "ix_cache_generations",
        "cache_entries",
        [
            "tenant_id",
            "model_alias",
            "generation_global",
            "generation_tenant",
            "generation_model",
            "cache_version",
        ],
    )
    op.create_table(
        "cache_generations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="CASCADE")),
        sa.Column("scope_type", sa.Text(), nullable=False),
        sa.Column("scope_value", sa.Text(), nullable=False, server_default=""),
        sa.Column("generation", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "scope_type",
            "scope_value",
            name="uq_cache_generation",
            postgresql_nulls_not_distinct=True,
        ),
        sa.CheckConstraint(
            "scope_type IN ('global','tenant','model','tag')", name="generation_scope"
        ),
        sa.CheckConstraint(
            "(scope_type = 'global') = (tenant_id IS NULL)", name="generation_tenant"
        ),
        sa.CheckConstraint("generation >= 0", name="generation_nonnegative"),
    )
    op.create_table(
        "cache_invalidations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("actor_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Uuid()),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("target", sa.Text(), nullable=False),
        sa.Column("generation_before", sa.Integer()),
        sa.Column("generation_after", sa.Integer()),
        sa.Column("entries_removed", sa.Integer()),
        sa.Column("reason", sa.String(200), nullable=False, server_default=""),
        sa.Column("request_id", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("actor_type IN ('admin','tenant_key')", name="invalidation_actor"),
    )
    op.create_index(
        "ix_invalidations_tenant_created", "cache_invalidations", ["tenant_id", "created_at", "id"]
    )


def downgrade() -> None:
    op.drop_table("cache_invalidations")
    op.drop_table("cache_generations")
    op.drop_index("ix_cache_generations", "cache_entries")
    for name in (
        "generation_global",
        "generation_tenant",
        "generation_model",
        "generation_tags",
        "tags",
        "cache_version",
        "freshness_class",
        "lexicon_version",
        "ttl_seconds_used",
    ):
        op.drop_column("cache_entries", name)
    op.drop_constraint("tenant_freshness_policy", "tenants", type_="check")
    op.drop_constraint("tenant_cache_max_ttl", "tenants", type_="check")
    for name in ("freshness_policy", "cache_max_ttl_seconds", "allow_self_service_invalidation"):
        op.drop_column("tenants", name)
