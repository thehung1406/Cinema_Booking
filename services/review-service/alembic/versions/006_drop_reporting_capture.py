"""Remove legacy reporting capture tables, triggers, views, and outbox rows."""

from alembic import op

revision = "review_006"
down_revision = "review_005"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        DROP TRIGGER IF EXISTS reporting_dirty ON reviews;
        DROP TRIGGER IF EXISTS reporting_dirty ON review_sentiments;
        DROP VIEW IF EXISTS reporting_export;
        DROP TABLE IF EXISTS report_snapshot_rows, report_snapshots, report_source_facts, report_dirty, report_source_state;
        DROP FUNCTION IF EXISTS report_touch(text, text);
        DROP FUNCTION IF EXISTS report_touch_reviews(), report_touch_review_sentiments();
        DROP INDEX IF EXISTS ix_reporting_unpublished_facts, ix_reporting_outbox_published_at;
        DELETE FROM outbox_events WHERE event_type IN ('ReportFactChanged.v1', 'ReportCheckpoint.v1');
        """
    )


def downgrade():
    raise RuntimeError("Reporting capture removed; repair forward")
