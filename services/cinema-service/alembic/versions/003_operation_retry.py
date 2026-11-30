"""Persist the Cinema worker's phase retry budget and due time."""

import sqlalchemy as sa
from alembic import op


revision = "cinema_003"
down_revision = "cinema_002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "cinema_operations",
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "cinema_operations", sa.Column("next_retry_at", sa.DateTime(timezone=True))
    )


def downgrade():
    raise RuntimeError("Reconcile pending Cinema recoveries before reverting the worker")
