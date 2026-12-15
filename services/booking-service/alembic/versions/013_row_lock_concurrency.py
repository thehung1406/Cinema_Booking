"""Replace showtime advisory locks in trigger functions with row locks."""

from alembic import op

revision = "booking_013"
down_revision = "booking_012"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
    CREATE OR REPLACE FUNCTION booking_checkout_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_OP='INSERT' THEN
        IF NEW.booking_status<>'PENDING' OR NEW.expires_at IS NULL OR NEW.expires_at<=clock_timestamp() THEN
          RAISE EXCEPTION 'Booking requires pending status and future deadline' USING ERRCODE='23514';
        END IF;
      ELSIF (NEW.user_id,NEW.showtime_id,NEW.booking_date,NEW.total_amount,NEW.currency,NEW.booking_version,
          NEW.expires_at,NEW.payment_method,NEW.customer_email,NEW.customer_full_name,NEW.customer_phone,
          NEW.catalog_film_snapshot::text,NEW.film_id,NEW.theater_id,NEW.theater_name,NEW.room_name,
          NEW.show_date,NEW.start_time,NEW.checkout_digest,NEW.idempotency_key,NEW.request_hash)
        IS DISTINCT FROM
        (OLD.user_id,OLD.showtime_id,OLD.booking_date,OLD.total_amount,OLD.currency,OLD.booking_version,
          OLD.expires_at,OLD.payment_method,OLD.customer_email,OLD.customer_full_name,OLD.customer_phone,
          OLD.catalog_film_snapshot::text,OLD.film_id,OLD.theater_id,OLD.theater_name,OLD.room_name,
          OLD.show_date,OLD.start_time,OLD.checkout_digest,OLD.idempotency_key,OLD.request_hash) THEN
        RAISE EXCEPTION 'Checkout facts are immutable' USING ERRCODE='23514';
      ELSIF OLD.accepted_payment_id IS NOT NULL AND NEW.accepted_payment_id IS DISTINCT FROM OLD.accepted_payment_id THEN
        RAISE EXCEPTION 'Accepted payment is immutable' USING ERRCODE='23514';
      END IF;
      IF NEW.accepted_payment_id IS NOT NULL AND (NEW.payment_status<>'PAID' OR NEW.booking_status<>'CONFIRMED') THEN
        RAISE EXCEPTION 'Accepted payment requires confirmed booking' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $$;

    CREATE OR REPLACE FUNCTION cinema_validate_booking_seat() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF TG_TABLE_NAME='tickets' THEN
        IF TG_OP='UPDATE' AND (NEW.booking_id,NEW.seat_id,NEW.price,NEW.seat_name,NEW.seat_type)
          IS DISTINCT FROM (OLD.booking_id,OLD.seat_id,OLD.price,OLD.seat_name,OLD.seat_type) THEN
          RAISE EXCEPTION 'Ticket snapshot is immutable' USING ERRCODE='23514';
        END IF;
      ELSE
        IF TG_OP='DELETE' AND OLD.status='BOOKED' THEN
          RAISE EXCEPTION 'Cannot delete booked seat' USING ERRCODE='23514';
        END IF;
        IF TG_OP='UPDATE' AND OLD.status='BOOKED' AND (NEW.showtime_id,NEW.seat_id,NEW.status)
          IS DISTINCT FROM (OLD.showtime_id,OLD.seat_id,OLD.status) THEN
          RAISE EXCEPTION 'Booked seat is immutable' USING ERRCODE='23514';
        END IF;
      END IF;
      RETURN COALESCE(NEW,OLD);
    END $$;

    CREATE OR REPLACE FUNCTION cinema_validate_ticket() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE b_id integer; s_id integer; buyer integer; ver integer;
        BEGIN
          IF NEW.status = 'PENDING' THEN
            IF TG_OP = 'UPDATE' AND OLD.status <> 'PENDING' THEN
              RAISE EXCEPTION 'Cannot revert ticket to PENDING' USING ERRCODE = '23514';
            END IF;
            IF NOT EXISTS (
              SELECT 1 FROM bookings b
              WHERE b.id = NEW.booking_id AND b.booking_status = 'PENDING' AND b.payment_status = 'PENDING'
            ) THEN
              RAISE EXCEPTION 'Pending ticket requires a pending booking' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
          END IF;
          IF NEW.status = 'CANCELLED' THEN
            IF TG_OP = 'UPDATE' AND OLD.status = 'USED' THEN
              RAISE EXCEPTION 'Used ticket cannot be cancelled' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
          END IF;
          IF TG_OP = 'UPDATE' AND (OLD.status = 'CANCELLED' OR (OLD.status = 'USED' AND NEW.status = 'ISSUED')) THEN
            RAISE EXCEPTION 'Invalid ticket status transition' USING ERRCODE = '23514';
          END IF;
          SELECT b.id, b.showtime_id, b.user_id, b.booking_version
          INTO b_id, s_id, buyer, ver
          FROM bookings b
          WHERE b.id = NEW.booking_id AND b.payment_status = 'PAID' AND b.booking_status = 'CONFIRMED' AND b.accepted_payment_id IS NOT NULL;
          IF NOT FOUND THEN
            RAISE EXCEPTION 'Ticket requires a paid, confirmed booking' USING ERRCODE = '23514';
          END IF;
          PERFORM 1 FROM seat_status
          WHERE showtime_id = s_id AND seat_id = NEW.seat_id AND status = 'BOOKED'
          FOR UPDATE;
          IF NOT FOUND THEN
            RAISE EXCEPTION 'Ticket requires the booked sales version' USING ERRCODE = '23514';
          END IF;
          IF EXISTS (
            SELECT 1 FROM tickets t JOIN bookings b ON b.id = t.booking_id
            WHERE b.showtime_id = s_id AND t.seat_id = NEW.seat_id
              AND t.status IN ('ISSUED', 'USED') AND t.id IS DISTINCT FROM NEW.id
          ) THEN
            RAISE EXCEPTION 'Seat already has an active ticket' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END $$;
    """
    )


def downgrade():
    op.execute(
        """
    CREATE OR REPLACE FUNCTION booking_checkout_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      PERFORM pg_advisory_xact_lock(7810,NEW.showtime_id);
      IF TG_OP='INSERT' THEN
        IF NEW.booking_status<>'PENDING' OR NEW.expires_at IS NULL OR NEW.expires_at<=clock_timestamp() THEN
          RAISE EXCEPTION 'Booking requires pending status and future deadline' USING ERRCODE='23514';
        END IF;
      ELSIF (NEW.user_id,NEW.showtime_id,NEW.booking_date,NEW.total_amount,NEW.currency,NEW.booking_version,
          NEW.expires_at,NEW.payment_method,NEW.customer_email,NEW.customer_full_name,NEW.customer_phone,
          NEW.catalog_film_snapshot::text,NEW.film_id,NEW.theater_id,NEW.theater_name,NEW.room_name,
          NEW.show_date,NEW.start_time,NEW.checkout_digest,NEW.idempotency_key,NEW.request_hash)
        IS DISTINCT FROM
        (OLD.user_id,OLD.showtime_id,OLD.booking_date,OLD.total_amount,OLD.currency,OLD.booking_version,
          OLD.expires_at,OLD.payment_method,OLD.customer_email,OLD.customer_full_name,OLD.customer_phone,
          OLD.catalog_film_snapshot::text,OLD.film_id,OLD.theater_id,OLD.theater_name,OLD.room_name,
          OLD.show_date,OLD.start_time,OLD.checkout_digest,OLD.idempotency_key,OLD.request_hash) THEN
        RAISE EXCEPTION 'Checkout facts are immutable' USING ERRCODE='23514';
      ELSIF OLD.accepted_payment_id IS NOT NULL AND NEW.accepted_payment_id IS DISTINCT FROM OLD.accepted_payment_id THEN
        RAISE EXCEPTION 'Accepted payment is immutable' USING ERRCODE='23514';
      END IF;
      IF NEW.accepted_payment_id IS NOT NULL AND (NEW.payment_status<>'PAID' OR NEW.booking_status<>'CONFIRMED') THEN
        RAISE EXCEPTION 'Accepted payment requires confirmed booking' USING ERRCODE='23514';
      END IF;
      RETURN NEW;
    END $$;

    CREATE OR REPLACE FUNCTION cinema_validate_booking_seat() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE show_id integer;
    BEGIN
      IF TG_TABLE_NAME='tickets' THEN
        SELECT showtime_id INTO show_id FROM bookings WHERE id=NEW.booking_id;
        PERFORM pg_advisory_xact_lock(7810,show_id);
        IF TG_OP='UPDATE' AND (NEW.booking_id,NEW.seat_id,NEW.price,NEW.seat_name,NEW.seat_type)
          IS DISTINCT FROM (OLD.booking_id,OLD.seat_id,OLD.price,OLD.seat_name,OLD.seat_type) THEN
          RAISE EXCEPTION 'Ticket snapshot is immutable' USING ERRCODE='23514';
        END IF;
      ELSE
        PERFORM pg_advisory_xact_lock(7810,COALESCE(NEW.showtime_id,OLD.showtime_id));
        IF TG_OP='DELETE' AND OLD.status='BOOKED' THEN
          RAISE EXCEPTION 'Cannot delete booked seat' USING ERRCODE='23514';
        END IF;
        IF TG_OP='UPDATE' AND OLD.status='BOOKED' AND (NEW.showtime_id,NEW.seat_id,NEW.status)
          IS DISTINCT FROM (OLD.showtime_id,OLD.seat_id,OLD.status) THEN
          RAISE EXCEPTION 'Booked seat is immutable' USING ERRCODE='23514';
        END IF;
      END IF;
      RETURN COALESCE(NEW,OLD);
    END $$;

    CREATE OR REPLACE FUNCTION cinema_validate_ticket() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE b_id integer; s_id integer; buyer integer; ver integer;
        BEGIN
          IF NEW.status = 'PENDING' THEN
            IF TG_OP = 'UPDATE' AND OLD.status <> 'PENDING' THEN
              RAISE EXCEPTION 'Cannot revert ticket to PENDING' USING ERRCODE = '23514';
            END IF;
            IF NOT EXISTS (
              SELECT 1 FROM bookings b
              WHERE b.id = NEW.booking_id AND b.booking_status = 'PENDING' AND b.payment_status = 'PENDING'
            ) THEN
              RAISE EXCEPTION 'Pending ticket requires a pending booking' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
          END IF;
          IF NEW.status = 'CANCELLED' THEN
            IF TG_OP = 'UPDATE' AND OLD.status = 'USED' THEN
              RAISE EXCEPTION 'Used ticket cannot be cancelled' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
          END IF;
          IF TG_OP = 'UPDATE' AND (OLD.status = 'CANCELLED' OR (OLD.status = 'USED' AND NEW.status = 'ISSUED')) THEN
            RAISE EXCEPTION 'Invalid ticket status transition' USING ERRCODE = '23514';
          END IF;
          SELECT b.id, b.showtime_id, b.user_id, b.booking_version
          INTO b_id, s_id, buyer, ver
          FROM bookings b
          WHERE b.id = NEW.booking_id AND b.payment_status = 'PAID' AND b.booking_status = 'CONFIRMED' AND b.accepted_payment_id IS NOT NULL;
          IF NOT FOUND THEN
            RAISE EXCEPTION 'Ticket requires a paid, confirmed booking' USING ERRCODE = '23514';
          END IF;
          PERFORM pg_advisory_xact_lock(7810, s_id);
          IF NOT EXISTS (
            SELECT 1 FROM seat_status
            WHERE showtime_id = s_id AND seat_id = NEW.seat_id AND status = 'BOOKED'
          ) THEN
            RAISE EXCEPTION 'Ticket requires the booked sales version' USING ERRCODE = '23514';
          END IF;
          IF EXISTS (
            SELECT 1 FROM tickets t JOIN bookings b ON b.id = t.booking_id
            WHERE b.showtime_id = s_id AND t.seat_id = NEW.seat_id
              AND t.status IN ('ISSUED', 'USED') AND t.id IS DISTINCT FROM NEW.id
          ) THEN
            RAISE EXCEPTION 'Seat already has an active ticket' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END $$;
    """
    )
