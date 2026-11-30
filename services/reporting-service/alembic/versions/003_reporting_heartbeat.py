"""Persist Reporting digest caches and index inbox retention."""

import sqlalchemy as sa
from alembic import op

from cinema_platform import reporting_retention_v1

revision = "reporting_003"
down_revision = "reporting_002"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("report_sources", sa.Column("projection_count", sa.BigInteger()))
    op.add_column("report_sources", sa.Column("projection_sha256", sa.String(64)))
    op.add_column("report_sources", sa.Column("checkpoint_count", sa.BigInteger()))
    op.add_column("report_sources", sa.Column("checkpoint_sha256", sa.String(64)))
    reporting_retention_v1.add_reporting_indexes(op)


def downgrade():
    reporting_retention_v1.drop_reporting_indexes(op)
    op.drop_column("report_sources", "checkpoint_sha256")
    op.drop_column("report_sources", "checkpoint_count")
    op.drop_column("report_sources", "projection_sha256")
    op.drop_column("report_sources", "projection_count")
