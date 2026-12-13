"""Queue changed hours for rollup reconciliation without proxy-side queries."""

import sqlalchemy as sa

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "rollup_dirty_hours", sa.Column("hour", sa.DateTime(timezone=True), primary_key=True)
    )
    op.execute("""
        CREATE FUNCTION queue_rollup_hour() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          INSERT INTO rollup_dirty_hours(hour)
            VALUES (date_trunc('hour', OLD.created_at, 'UTC'))
            ON CONFLICT (hour) DO UPDATE SET hour=excluded.hour;
          IF TG_OP = 'UPDATE' AND NEW.created_at IS DISTINCT FROM OLD.created_at THEN
            INSERT INTO rollup_dirty_hours(hour)
              VALUES (date_trunc('hour', NEW.created_at, 'UTC'))
              ON CONFLICT (hour) DO UPDATE SET hour=excluded.hour;
          END IF;
          IF TG_OP = 'DELETE' THEN
            DELETE FROM rollup_processed_logs WHERE request_log_id=OLD.id;
          END IF;
          RETURN NULL;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER request_logs_rollup_changed AFTER UPDATE OR DELETE ON request_logs
        FOR EACH ROW EXECUTE FUNCTION queue_rollup_hour()
    """)
    # Rebuild previously processed hours to apply corrected metric definitions.
    op.execute("""
        INSERT INTO rollup_dirty_hours(hour)
        SELECT DISTINCT hour FROM usage_rollups_hourly ON CONFLICT DO NOTHING
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER request_logs_rollup_changed ON request_logs")
    op.execute("DROP FUNCTION queue_rollup_hour()")
    op.drop_table("rollup_dirty_hours")
