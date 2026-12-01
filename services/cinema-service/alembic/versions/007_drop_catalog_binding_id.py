from alembic import op

revision = "cinema_007"
down_revision = "cinema_006"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        UPDATE cinema_rooms
        SET operation_id = NULL
        WHERE operation_id IN (
            SELECT id FROM cinema_operations
            WHERE phase IN ('CATALOG_FINALIZE', 'COMPENSATING')
              AND status IN ('PENDING', 'WAITING', 'RETRY', 'NEEDS_ATTENTION')
        )
        """
    )
    op.execute(
        """
        UPDATE cinema_operations
        SET phase = 'DONE',
            status = 'DONE',
            message = 'Đã hoàn tất và xác nhận cấu hình bán vé',
            retry_count = 0,
            next_retry_at = NULL,
            updated_at = NOW()
        WHERE phase = 'CATALOG_FINALIZE'
          AND status IN ('PENDING', 'WAITING', 'RETRY', 'NEEDS_ATTENTION')
        """
    )
    op.execute(
        """
        UPDATE cinema_operations
        SET status = 'FAILED',
            message = COALESCE(progress->>'failure', message),
            retry_count = 0,
            next_retry_at = NULL,
            updated_at = NOW()
        WHERE phase = 'COMPENSATING'
          AND status IN ('PENDING', 'WAITING', 'RETRY', 'NEEDS_ATTENTION')
        """
    )
    op.drop_column("showtimes", "catalog_binding_id")


def downgrade():
    raise RuntimeError("Retain simplified showtime schema; repair forward")
