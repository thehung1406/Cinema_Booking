"""Persist seat holds; deploy only after draining the Redis hold store."""
from alembic import op
from sqlalchemy import text

revision = 'booking_012'
down_revision = 'booking_011'
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    if connection.scalar(text("SELECT EXISTS(SELECT 1 FROM bookings WHERE booking_status='PENDING')")):
        raise RuntimeError('Drain pending checkouts and Redis holds before booking_012')
    op.execute("""
        ALTER TABLE seat_status
          ADD COLUMN hold_by_user_id integer,
          ADD COLUMN hold_token varchar(36),
          ADD COLUMN hold_expired_at timestamptz,
          ADD COLUMN hold_configuration_digest varchar(64),
          ADD COLUMN hold_attempt_id varchar(36);
        ALTER TABLE bookings ADD COLUMN hold_token varchar(36);
        ALTER TABLE seat_status DROP CONSTRAINT ck_seat_state;
        ALTER TABLE seat_status ADD CONSTRAINT ck_seat_state CHECK(status IN ('AVAILABLE','HOLD','BOOKED'));
        ALTER TABLE seat_status ADD CONSTRAINT ck_seat_hold_metadata CHECK (
          (status='HOLD' AND hold_by_user_id IS NOT NULL AND hold_token IS NOT NULL
            AND hold_expired_at IS NOT NULL AND hold_configuration_digest IS NOT NULL)
          OR (status<>'HOLD' AND hold_by_user_id IS NULL AND hold_token IS NULL
            AND hold_expired_at IS NULL AND hold_configuration_digest IS NULL AND hold_attempt_id IS NULL));
        CREATE INDEX ix_seat_status_hold_expired ON seat_status(hold_expired_at) WHERE status='HOLD';
        CREATE INDEX ix_seat_status_hold_owner ON seat_status(showtime_id,hold_by_user_id) WHERE status='HOLD';
        CREATE FUNCTION booking_hold_token_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP='INSERT' AND NEW.hold_token IS NULL THEN
            RAISE EXCEPTION 'New booking requires hold token' USING ERRCODE='23514';
          END IF;
          IF TG_OP='UPDATE' AND NEW.hold_token IS DISTINCT FROM OLD.hold_token THEN
            RAISE EXCEPTION 'Booking hold token is immutable' USING ERRCODE='23514';
          END IF;
          RETURN NEW;
        END $$;
        CREATE TRIGGER booking_hold_token BEFORE INSERT OR UPDATE ON bookings
          FOR EACH ROW EXECUTE FUNCTION booking_hold_token_guard();
    """)


def downgrade():
    raise RuntimeError('Persistent holds require coordinated backup recovery; repair forward')
