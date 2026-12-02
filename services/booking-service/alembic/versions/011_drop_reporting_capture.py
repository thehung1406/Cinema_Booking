"""Remove legacy reporting capture tables, triggers, views, and outbox rows."""

from alembic import op

revision = "booking_011"
down_revision = "booking_010"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        DROP TRIGGER IF EXISTS reporting_dirty ON bookings;
        DROP TRIGGER IF EXISTS reporting_dirty ON tickets;
        DROP TRIGGER IF EXISTS reporting_dirty ON seat_status;
        DROP VIEW IF EXISTS reporting_export;
        DROP TABLE IF EXISTS report_snapshot_rows, report_snapshots, report_source_facts, report_dirty, report_source_state;
        DROP FUNCTION IF EXISTS report_touch(text, text);
        DROP FUNCTION IF EXISTS report_touch_bookings(), report_touch_tickets(), report_touch_seat_status(),
            report_touch_booking_details(), report_touch_booking_payment_receipts(),
            report_touch_booking_sales_configurations(), report_touch_booking_sales_gates();
        DROP INDEX IF EXISTS ix_reporting_unpublished_facts, ix_reporting_outbox_published_at;
        DELETE FROM outbox_events WHERE event_type IN ('ReportFactChanged.v1', 'ReportCheckpoint.v1');
        """
    )


def downgrade():
    raise RuntimeError("Reporting capture removed; repair forward")
