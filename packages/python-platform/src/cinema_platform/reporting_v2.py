"""Frozen reporting capture schema for pending revisions and idle heartbeats."""

from sqlalchemy import text

SEED_MISSING_KEYS = """
INSERT INTO report_dirty(kind,key)
SELECT e.kind,e.key FROM reporting_export e
WHERE NOT EXISTS (SELECT 1 FROM report_dirty d WHERE (d.kind,d.key)=(e.kind,e.key))
  AND NOT EXISTS (SELECT 1 FROM report_source_facts f WHERE (f.kind,f.key)=(e.kind,e.key))
ON CONFLICT DO NOTHING
"""


def seed_missing_keys(connection):
    connection.execute(text(SEED_MISSING_KEYS))


def upgrade_capture(op):
    op.execute("""
        ALTER TABLE report_source_state
          ADD COLUMN needs_checkpoint boolean NOT NULL DEFAULT true,
          ADD COLUMN last_checkpoint_count bigint,
          ADD COLUMN last_checkpoint_sha256 text;

        ALTER TABLE report_dirty ADD COLUMN pending boolean NOT NULL DEFAULT true;
        UPDATE report_dirty d SET pending=false FROM report_source_facts f
        WHERE (d.kind,d.key)=(f.kind,f.key) AND d.version<=f.version;

        CREATE OR REPLACE FUNCTION report_touch(p_kind text,p_key text)
        RETURNS void LANGUAGE sql AS $$
          INSERT INTO report_dirty(kind,key) SELECT p_kind,p_key WHERE p_key IS NOT NULL
          ON CONFLICT(kind,key) DO UPDATE
            SET version=report_dirty.version+1,changed_at=clock_timestamp(),pending=true;
        $$;

        CREATE INDEX ix_report_dirty_pending ON report_dirty (kind,key) WHERE pending;
        CREATE INDEX ix_reporting_unpublished_facts ON outbox_events (event_type)
          WHERE event_type='ReportFactChanged.v1' AND status<>'PUBLISHED';
        """)
    op.execute(SEED_MISSING_KEYS)
