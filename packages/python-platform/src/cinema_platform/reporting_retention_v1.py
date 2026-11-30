"""Frozen index DDL for Reporting retention in the owner databases."""

import sqlalchemy as sa


def add_source_indexes(op):
    op.create_index(
        "ix_reporting_outbox_published_at",
        "outbox_events",
        ["published_at", "event_id"],
        postgresql_where=sa.text("""status = 'PUBLISHED' AND destination = 'public'
               AND event_type IN ('ReportFactChanged.v1', 'ReportCheckpoint.v1')
               AND published_at IS NOT NULL"""),
    )
    op.create_index(
        "ix_reporting_snapshots_created_at", "report_snapshots", ["created_at", "id"]
    )


def drop_source_indexes(op):
    op.drop_index("ix_reporting_snapshots_created_at", table_name="report_snapshots")
    op.drop_index("ix_reporting_outbox_published_at", table_name="outbox_events")


def add_reporting_indexes(op):
    op.create_index(
        "ix_reporting_inbox_processed_at",
        "inbox_events",
        ["processed_at", "event_id"],
        postgresql_where=sa.text("consumer = 'reporting.facts.v1'"),
    )


def drop_reporting_indexes(op):
    op.drop_index("ix_reporting_inbox_processed_at", table_name="inbox_events")
