"""Add durable relay claims to existing outbox tables."""

import sqlalchemy as sa


def add_outbox_lease(op):
    op.add_column("outbox_events", sa.Column("lease_token", sa.String(36)))
    op.add_column("outbox_events", sa.Column("lease_until", sa.DateTime(timezone=True)))
    op.create_index(
        "ix_outbox_events_lease_until", "outbox_events", ["lease_until"],
        postgresql_where=sa.text("lease_until IS NOT NULL"),
        sqlite_where=sa.text("lease_until IS NOT NULL"),
    )


def drop_outbox_lease(op):
    op.execute("UPDATE outbox_events SET status = 'PENDING' WHERE status = 'PUBLISHING'")
    op.drop_index("ix_outbox_events_lease_until", table_name="outbox_events")
    op.drop_column("outbox_events", "lease_until")
    op.drop_column("outbox_events", "lease_token")
