"""Add durable outbox publish leases."""

from alembic import op

from cinema_platform import migrations_v2


revision = "notification_002"
down_revision = "notification_001"
branch_labels = None
depends_on = None


def upgrade():
    migrations_v2.add_outbox_lease(op)


def downgrade():
    migrations_v2.drop_outbox_lease(op)
