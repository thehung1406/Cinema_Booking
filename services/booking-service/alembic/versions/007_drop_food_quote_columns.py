from alembic import op
from sqlalchemy import inspect

revision = "booking_007"
down_revision = "booking_006"
branch_labels = None
depends_on = None


def upgrade():
    columns = {col["name"] for col in inspect(op.get_bind()).get_columns("bookings")}
    for name in ("food_quote_id", "food_quote_version", "food_quote_expires_at"):
        if name in columns:
            op.drop_column("bookings", name)


def downgrade():
    raise RuntimeError("Retain simplified booking schema; repair forward")
