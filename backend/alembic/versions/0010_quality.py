"""Tenant quality controls, cascade steps and judge accounting; reversible."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

TENANT_COLUMNS = (
    sa.Column("cascade_mode", sa.Text(), nullable=False, server_default="off"),
    sa.Column("cascade_max_escalations", sa.Integer(), nullable=False, server_default="1"),
    sa.Column("on_uncertain", sa.Text(), nullable=False, server_default="accept"),
    sa.Column("judge_mode", sa.Text(), nullable=False, server_default="off"),
    sa.Column("judge_sample_rate", sa.Float(), nullable=False, server_default="0.01"),
    sa.Column("judge_model", sa.Text()),
    sa.Column("judge_max_per_minute", sa.Integer(), nullable=False, server_default="2"),
    sa.Column("judge_timeout", sa.Float(), nullable=False, server_default="10"),
    sa.Column("quality_sampling_rate", sa.Float(), nullable=False, server_default="1"),
    sa.Column("cascade_adaptive_bypass", sa.Boolean(), nullable=False, server_default="false"),
)
CONSTRAINTS = {
    "cascade_mode": "cascade_mode IN ('off','shadow','on')",
    "cascade_max_escalations": "cascade_max_escalations BETWEEN 0 AND 2",
    "on_uncertain": "on_uncertain IN ('accept','escalate','judge')",
    "judge_mode": "judge_mode IN ('off','uncertain','sampled')",
    "judge_sample_rate": "judge_sample_rate BETWEEN 0 AND 1",
    "judge_max_per_minute": "judge_max_per_minute BETWEEN 0 AND 1000",
    "judge_timeout": "judge_timeout > 0 AND judge_timeout <= 60",
    "quality_sampling_rate": "quality_sampling_rate BETWEEN 0 AND 1",
}
LOG_TEXT = (
    "cascade_mode",
    "cascade_outcome",
    "escalated_from_tier",
    "final_tier",
    "quality_verdict",
    "quality_source",
)
LOG_COLUMNS = (
    *(sa.Column(name, sa.Text()) for name in LOG_TEXT),
    sa.Column("cascade_steps", sa.Integer()),
    sa.Column("quality_score", sa.Float()),
    sa.Column("quality_failed_checks", ARRAY(sa.Text())),
    sa.Column("judge_used", sa.Boolean()),
    sa.Column("judge_score", sa.Integer()),
    sa.Column("evaluation_latency_us", sa.BigInteger()),
    sa.Column("cost_final_step", sa.Numeric(18, 8)),
    sa.Column("cost_cascade_overhead", sa.Numeric(18, 8)),
)


def upgrade() -> None:
    for column in TENANT_COLUMNS:
        op.add_column("tenants", column)
    for name, condition in CONSTRAINTS.items():
        op.create_check_constraint("tenant_" + name, "tenants", condition)
    for column in LOG_COLUMNS:
        op.add_column("request_logs", column)
    op.create_table(
        "request_cascade_steps",
        sa.Column("request_log_id", sa.Uuid(), sa.ForeignKey("request_logs.id"), primary_key=True),
        sa.Column("step_number", sa.Integer(), primary_key=True),
        sa.Column("tier", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("deployment", sa.Text()),
        sa.Column("tokens", sa.BigInteger(), nullable=False),
        sa.Column("prompt_tokens", sa.BigInteger(), nullable=False),
        sa.Column("completion_tokens", sa.BigInteger(), nullable=False),
        sa.Column("cost", sa.Numeric(18, 8), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("score", sa.Float(), nullable=False),
        sa.Column("failed_checks", ARRAY(sa.Text()), nullable=False),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "decision IN ('accept','escalate','blocked','skipped','final')",
            name="cascade_step_decision",
        ),
    )
    op.create_table(
        "judge_calls",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "request_log_id",
            sa.Uuid(),
            sa.ForeignKey("request_logs.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("judge_model", sa.Text(), nullable=False),
        sa.Column("tokens", sa.BigInteger(), nullable=False),
        sa.Column("cost", sa.Numeric(18, 8), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.Column("verdict", sa.Text()),
        sa.Column("deterministic_verdict", sa.Text()),
        sa.Column("score", sa.Integer()),
        sa.Column("status", sa.Text(), nullable=False),
    )
    op.add_column("cache_entries", sa.Column("quality_metadata", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("cache_entries", "quality_metadata")
    op.drop_table("judge_calls")
    op.drop_table("request_cascade_steps")
    for column in reversed(LOG_COLUMNS):
        op.drop_column("request_logs", column.name)
    for name in reversed(CONSTRAINTS):
        op.drop_constraint("tenant_" + name, "tenants", type_="check")
    for column in reversed(TENANT_COLUMNS):
        op.drop_column("tenants", column.name)
