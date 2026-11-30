"""Add durable outbox publish leases."""

from alembic import op

from cinema_platform import migrations_v2


revision = "payment_003"
down_revision = "payment_002"
branch_labels = None
depends_on = None


def upgrade():
    migrations_v2.add_outbox_lease(op)


def downgrade():
    migrations_v2.drop_outbox_lease(op)
