"""Remove legacy reporting capture tables, triggers, views, and outbox rows."""

from alembic import op

revision = "cinema_010"
down_revision = "cinema_009"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        DROP TRIGGER IF EXISTS reporting_dirty ON showtimes;
        DROP TRIGGER IF EXISTS reporting_sales_dirty ON theaters;
        DROP TRIGGER IF EXISTS reporting_sales_dirty ON cinema_rooms;
        DROP TRIGGER IF EXISTS reporting_sales_dirty ON seats;
        DROP TRIGGER IF EXISTS reporting_sales_dirty ON seat_types;
        DROP TRIGGER IF EXISTS reporting_sales_dirty ON room_types;
        DROP VIEW IF EXISTS reporting_export;
        DROP TABLE IF EXISTS report_snapshot_rows, report_snapshots, report_source_facts, report_dirty, report_source_state;
        DROP FUNCTION IF EXISTS report_touch(text, text);
        DROP FUNCTION IF EXISTS report_touch_showtimes(), report_touch_sales_rooms();
        DROP INDEX IF EXISTS ix_reporting_unpublished_facts, ix_reporting_outbox_published_at;
        DELETE FROM outbox_events WHERE event_type IN ('ReportFactChanged.v1', 'ReportCheckpoint.v1');
        """
    )


def downgrade():
    raise RuntimeError("Reporting capture removed; repair forward")
