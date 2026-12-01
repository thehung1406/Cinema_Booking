from alembic import op

revision = "cinema_006"
down_revision = "cinema_005"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_column("showtimes", "catalog_binding_id")


def downgrade():
    raise RuntimeError("Retain simplified showtime schema; repair forward")
