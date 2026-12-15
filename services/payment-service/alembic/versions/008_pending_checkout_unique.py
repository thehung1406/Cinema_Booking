"""Enforce at most one PENDING payment per (booking_id, checkout_version)."""

from alembic import op
import sqlalchemy as sa

revision = "payment_008"
down_revision = "payment_007"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    dup = conn.execute(
        sa.text(
            "SELECT booking_id, checkout_version FROM payments "
            "WHERE status = 'PENDING' "
            "GROUP BY booking_id, checkout_version "
            "HAVING COUNT(*) > 1 LIMIT 1"
        )
    ).first()
    if dup is not None:
        raise RuntimeError(
            f"Duplicate PENDING payment exists for booking {dup[0]} version {dup[1]}"
        )
    op.create_index(
        "uq_payment_pending_checkout",
        "payments",
        ["booking_id", "checkout_version"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING'"),
    )


def downgrade():
    op.drop_index("uq_payment_pending_checkout", table_name="payments")
