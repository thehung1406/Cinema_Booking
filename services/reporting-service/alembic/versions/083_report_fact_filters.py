"""Index report configuration filters and historical booking joins."""

from alembic import op
from sqlalchemy import text

revision = "reporting_083"
down_revision = "reporting_003"
branch_labels = None
depends_on = None

LIVE_CONFIG = text("source = 'booking' AND kind = 'config' AND deleted IS FALSE")
# Booking exports a DATE as YYYY-MM-DD. Index that text in byte order.
SHOW_DATE = text("(fact->'payload'->>'show_date') COLLATE \"C\"")


def upgrade():
    op.create_index(
        "ix_report_facts_config_show_date",
        "report_facts",
        [SHOW_DATE],
        postgresql_where=LIVE_CONFIG,
    )
    op.create_index(
        "ix_report_facts_config_film_show_date",
        "report_facts",
        [text("(fact->'payload'->>'film_id')"), SHOW_DATE],
        postgresql_where=LIVE_CONFIG,
    )
    op.create_index(
        "ix_report_facts_config_theater_show_date",
        "report_facts",
        [text("(fact->'payload'->>'theater_id')"), SHOW_DATE],
        postgresql_where=LIVE_CONFIG,
    )
    op.create_index(
        "ix_report_facts_booking_config_key",
        "report_facts",
        [
            text(
                "((fact->'payload'->>'showtime_id') || ':' || "
                "(fact->'payload'->>'sales_version'))"
            )
        ],
        postgresql_where=text(
            "source = 'booking' AND kind = 'booking' AND deleted IS FALSE"
        ),
    )


def downgrade():
    op.drop_index("ix_report_facts_booking_config_key", table_name="report_facts")
    op.drop_index("ix_report_facts_config_theater_show_date", table_name="report_facts")
    op.drop_index("ix_report_facts_config_film_show_date", table_name="report_facts")
    op.drop_index("ix_report_facts_config_show_date", table_name="report_facts")
