"""Keep the current sales acknowledgement on each showtime."""

from alembic import op
import sqlalchemy as sa

revision = "cinema_008"
down_revision = "cinema_007"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "showtimes",
        sa.Column("sales_acknowledged", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute("""
        UPDATE showtimes AS showtime
        SET sales_acknowledged = TRUE
        FROM sales_publications AS publication
        WHERE publication.showtime_id = showtime.id
          AND publication.sales_version = showtime.sales_version
          AND publication.acknowledged
    """)
    op.execute("DROP TRIGGER publication_immutable ON sales_publications")
    op.drop_table("sales_publications")
    op.execute("DROP FUNCTION cinema_publication_immutable()")
    op.drop_column("cinema_rooms", "operation_id")
    op.drop_table("cinema_operations")


def downgrade():
    raise RuntimeError("Historical publications and operations cannot be reconstructed; repair forward")
