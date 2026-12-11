"""Opt-in tenant routing and nullable decision metadata."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

SETTINGS = {
    "mode": ("off", "'off','shadow','on'"),
    "policy": ("balanced", "'cost','balanced','quality'"),
    "default_tier": ("powerful", "'small','medium','powerful'"),
    "engine": ("rules", "'rules','ml'"),
}
LOG_TEXT = (
    "routed_tier",
    "routed_model",
    "route_policy",
    "route_engine",
    "router_version",
    "route_overridden_by",
    "route_mode",
    "shadow_tier",
)


def upgrade() -> None:
    for name, (default, choices) in SETTINGS.items():
        column = "routing_" + name
        op.add_column(
            "tenants", sa.Column(column, sa.Text(), nullable=False, server_default=default)
        )
        op.create_check_constraint("tenant_" + column, "tenants", f"{column} IN ({choices})")
    for name in LOG_TEXT:
        op.add_column("request_logs", sa.Column(name, sa.Text()))
    op.add_column("request_logs", sa.Column("route_confidence", sa.Numeric(18, 8)))
    op.add_column("request_logs", sa.Column("route_reasons", ARRAY(sa.Text())))
    op.add_column("request_logs", sa.Column("route_latency_us", sa.BigInteger()))


def downgrade() -> None:
    for name in (*LOG_TEXT, "route_confidence", "route_reasons", "route_latency_us"):
        op.drop_column("request_logs", name)
    for name in reversed(SETTINGS):
        column = "routing_" + name
        op.drop_constraint("tenant_" + column, "tenants", type_="check")
        op.drop_column("tenants", column)
