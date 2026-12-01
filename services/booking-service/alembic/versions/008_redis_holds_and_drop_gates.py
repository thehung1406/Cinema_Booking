"""Move holds to Redis, fold sales gate into sales configuration, and drop reservations."""

from alembic import op

revision = "booking_008"
down_revision = "booking_007"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        r"""
        CREATE OR REPLACE FUNCTION booking_sales_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE' OR (
            NEW.showtime_id, NEW.sales_version, NEW.digest, NEW.film_id, NEW.room_id, NEW.theater_id,
            NEW.show_date, NEW.start_time, NEW.end_time, NEW.status, NEW.snapshot::text, NEW.imported_at
          ) IS DISTINCT FROM (
            OLD.showtime_id, OLD.sales_version, OLD.digest, OLD.film_id, OLD.room_id, OLD.theater_id,
            OLD.show_date, OLD.start_time, OLD.end_time, OLD.status, OLD.snapshot::text, OLD.imported_at
          ) THEN
            RAISE EXCEPTION 'Published sales configuration is immutable' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END $$;

        ALTER TABLE booking_sales_configurations
            ADD COLUMN is_current BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN is_open BOOLEAN NOT NULL DEFAULT FALSE,
            ADD COLUMN epoch INTEGER NOT NULL DEFAULT 0,
            ADD COLUMN action VARCHAR(20) NOT NULL DEFAULT 'INIT';

        UPDATE booking_sales_configurations c
        SET is_current = TRUE,
            is_open = g.is_open,
            epoch = g.epoch,
            action = g.action
        FROM booking_sales_gates g
        WHERE g.showtime_id = c.showtime_id
          AND g.sales_version = c.sales_version;

        CREATE UNIQUE INDEX uq_sales_config_current
            ON booking_sales_configurations (showtime_id)
            WHERE is_current IS TRUE;

        CREATE OR REPLACE VIEW reporting_export AS
        SELECT 'booking'::text kind, b.id::text key,
               jsonb_build_object(
                   'id', b.id, 'showtime_id', b.showtime_id, 'sales_version', b.sales_version,
                   'total_amount', b.total_amount::text,
                   'booking_status', b.booking_status, 'payment_status', b.payment_status,
                   'accepted_checkout_version', (
                       SELECT p.booking_version FROM booking_payment_receipts p
                       WHERE p.booking_id = b.id AND p.outcome = 'CONFIRMED' LIMIT 1
                   ),
                   'accepted_payment_id', (
                       SELECT p.payment_id FROM booking_payment_receipts p
                       WHERE p.booking_id = b.id AND p.outcome = 'CONFIRMED' LIMIT 1
                   ),
                   'seats', COALESCE((
                       SELECT jsonb_agg(jsonb_build_object(
                           'seat_id', t.seat_id,
                           'valid_ticket', t.status IN ('ISSUED', 'USED')
                       )) FROM tickets t WHERE t.booking_id = b.id
                   ), '[]'::jsonb)
               ) || jsonb_strip_nulls(jsonb_build_object('film_title', COALESCE(
                   CASE WHEN json_typeof(b.catalog_film_snapshot->'title') = 'string'
                       THEN NULLIF(btrim(b.catalog_film_snapshot->>'title', E' \t\n\r'), '') END,
                   CASE WHEN jsonb_typeof(c.snapshot->'film'->'title') = 'string'
                       THEN NULLIF(btrim(c.snapshot->'film'->>'title', E' \t\n\r'), '') END
               ))) payload
        FROM bookings b
        LEFT JOIN booking_sales_configurations c
          ON c.showtime_id = b.showtime_id AND c.sales_version = b.sales_version
        UNION ALL
        SELECT 'config', c.showtime_id::text || ':' || c.sales_version::text,
               jsonb_build_object('showtime_id', c.showtime_id, 'sales_version', c.sales_version,
                   'is_current', c.is_current,
                   'film_id', c.film_id, 'theater_id', c.theater_id, 'show_date', c.show_date,
                   'status', c.status, 'active_seat_ids', COALESCE((
                       SELECT jsonb_agg((s->>'id')::int ORDER BY (s->>'id')::int)
                       FROM jsonb_array_elements(c.snapshot::jsonb->'seats') s
                       WHERE s->>'status' = 'ACTIVE'
                   ), '[]'::jsonb)) FROM booking_sales_configurations c
        UNION ALL
        SELECT 'booked_seats', showtime_id::text, jsonb_build_object('showtime_id', showtime_id,
            'seat_ids', jsonb_agg(seat_id ORDER BY seat_id))
        FROM seat_status WHERE status = 'BOOKED' GROUP BY showtime_id;

        SELECT report_touch('config', showtime_id::text || ':' || sales_version::text)
        FROM booking_sales_configurations;
        DELETE FROM report_dirty d
        WHERE d.kind = 'gate'
          AND NOT EXISTS (
              SELECT 1 FROM report_source_facts f WHERE f.kind = 'gate' AND f.key = d.key
          );
        SELECT report_touch('gate', key)
        FROM report_source_facts
        WHERE kind = 'gate' AND deleted IS FALSE;

        DROP TRIGGER IF EXISTS reporting_dirty ON booking_sales_gates;
        DROP FUNCTION IF EXISTS report_touch_booking_sales_gates();
        DROP TABLE booking_sales_gates;
        """
    )

    op.execute(
        """
        DROP TRIGGER IF EXISTS seat_reservation ON seat_status;
        DROP FUNCTION IF EXISTS seat_reservation_guard();
        DROP TRIGGER IF EXISTS ticket_reservation ON tickets;
        DROP FUNCTION IF EXISTS ticket_reservation_guard();

        CREATE OR REPLACE FUNCTION cinema_validate_booking_seat() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE target_show integer; target_version integer; buyer integer; payload jsonb;
                gate_version integer; gate_open boolean; seat jsonb;
        BEGIN
          IF TG_TABLE_NAME = 'tickets' THEN
            SELECT showtime_id, sales_version, user_id INTO target_show, target_version, buyer
            FROM bookings WHERE id = NEW.booking_id;
          ELSE
            target_show := NEW.showtime_id;
            target_version := NEW.sales_version;
          END IF;
          PERFORM pg_advisory_xact_lock(7810, target_show);
          SELECT sales_version, is_open INTO gate_version, gate_open
          FROM booking_sales_configurations
          WHERE showtime_id = target_show AND is_current IS TRUE;
          IF NOT FOUND THEN
            RAISE EXCEPTION 'No acknowledged sales configuration' USING ERRCODE = '23514';
          END IF;
          SELECT snapshot INTO payload
          FROM booking_sales_configurations
          WHERE showtime_id = target_show AND sales_version = target_version;
          IF payload IS NULL THEN
            RAISE EXCEPTION 'Unknown sales version' USING ERRCODE = '23514';
          END IF;
          SELECT value INTO seat
          FROM jsonb_array_elements(payload->'seats')
          WHERE (value->>'id')::integer = NEW.seat_id;
          IF seat IS NULL THEN
            RAISE EXCEPTION 'Seat is not in published configuration' USING ERRCODE = '23514';
          END IF;
          IF TG_TABLE_NAME = 'seat_status' THEN
            IF TG_OP = 'UPDATE' AND OLD.status = 'BOOKED' AND
               (NEW.seat_id, NEW.showtime_id, NEW.sales_version, NEW.status)
                 IS DISTINCT FROM (OLD.seat_id, OLD.showtime_id, OLD.sales_version, OLD.status) THEN
              RAISE EXCEPTION 'Booked sales reference is immutable' USING ERRCODE = '23514';
            END IF;
            IF NEW.status = 'BOOKED' AND (TG_OP = 'INSERT' OR OLD.status <> 'BOOKED') THEN
              IF seat->>'status' <> 'ACTIVE' OR target_version <> gate_version THEN
                RAISE EXCEPTION 'Cannot book seat with stale sales version or inactive seat' USING ERRCODE = '23514';
              END IF;
            END IF;
          ELSE
            IF TG_OP = 'INSERT' AND (
              NEW.price <> (seat->>'price')::numeric
              OR EXISTS (
                SELECT 1 FROM seat_status ss
                WHERE ss.showtime_id = target_show AND ss.seat_id = NEW.seat_id AND ss.status = 'BOOKED'
              )
            ) THEN
              RAISE EXCEPTION 'Ticket requires published price and unbooked seat' USING ERRCODE = '23514';
            END IF;
            IF TG_OP = 'UPDATE' AND (NEW.price, NEW.seat_id, NEW.booking_id)
                 IS DISTINCT FROM (OLD.price, OLD.seat_id, OLD.booking_id) THEN
              RAISE EXCEPTION 'Booking seat snapshot cannot change' USING ERRCODE = '23514';
            END IF;
          END IF;
          RETURN NEW;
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
          SELECT b.id, b.showtime_id, b.user_id, b.sales_version
          INTO b_id, s_id, buyer, ver
          FROM bookings b
          WHERE b.id = NEW.booking_id AND b.payment_status = 'PAID' AND b.booking_status = 'CONFIRMED';
          IF NOT FOUND THEN
            RAISE EXCEPTION 'Ticket requires a paid, confirmed booking' USING ERRCODE = '23514';
          END IF;
          PERFORM pg_advisory_xact_lock(7810, s_id);
          IF NOT EXISTS (
            SELECT 1 FROM seat_status
            WHERE showtime_id = s_id AND seat_id = NEW.seat_id AND status = 'BOOKED' AND sales_version = ver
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

        UPDATE seat_status SET status = 'AVAILABLE' WHERE status = 'HOLD';
        ALTER TABLE seat_status DROP CONSTRAINT ck_seat_state;
        ALTER TABLE seat_status ADD CONSTRAINT ck_seat_state CHECK (status IN ('AVAILABLE', 'BOOKED'));
        DROP INDEX IF EXISTS ix_seat_status_hold_expired;
        DROP INDEX IF EXISTS ix_seat_status_reservation_id;
        ALTER TABLE seat_status
            DROP COLUMN reservation_id,
            DROP COLUMN hold_by_user_id,
            DROP COLUMN hold_expired_at;
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION booking_sales_version_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE current_version integer;
        BEGIN
          PERFORM pg_advisory_xact_lock(7810, NEW.showtime_id);
          SELECT sales_version INTO current_version
          FROM booking_sales_configurations
          WHERE showtime_id = NEW.showtime_id AND is_current IS TRUE;
          IF NOT FOUND OR NOT EXISTS (
            SELECT 1 FROM booking_sales_configurations
            WHERE showtime_id = NEW.showtime_id AND sales_version = NEW.sales_version
          ) THEN
            RAISE EXCEPTION 'Booking needs an acknowledged sales version' USING ERRCODE = '23514';
          END IF;
          IF TG_OP = 'INSERT' AND NEW.sales_version <> current_version THEN
            RAISE EXCEPTION 'Booking needs the current sales version' USING ERRCODE = '23514';
          END IF;
          IF TG_OP = 'UPDATE' AND (NEW.showtime_id, NEW.sales_version) IS DISTINCT FROM (OLD.showtime_id, OLD.sales_version) THEN
            RAISE EXCEPTION 'Booking sales reference is immutable' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END $$;

        CREATE OR REPLACE FUNCTION booking_checkout_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'INSERT' THEN
            IF NEW.booking_status <> 'PENDING'
               OR COALESCE(NEW.expires_at, NEW.booking_date + interval '10 minutes') <= clock_timestamp() THEN
              RAISE EXCEPTION 'Booking checkout requires pending status and future deadline' USING ERRCODE = '23514';
            END IF;
          ELSIF (NEW.user_id, NEW.showtime_id, NEW.sales_version, NEW.total_amount, NEW.currency,
                 NEW.booking_version, NEW.expires_at, NEW.payment_method, NEW.customer_email,
                 NEW.customer_full_name, NEW.customer_phone, NEW.catalog_film_snapshot::text)
            IS DISTINCT FROM (OLD.user_id, OLD.showtime_id, OLD.sales_version, OLD.total_amount, OLD.currency,
                 OLD.booking_version, OLD.expires_at, OLD.payment_method, OLD.customer_email,
                 OLD.customer_full_name, OLD.customer_phone, OLD.catalog_film_snapshot::text) THEN
            RAISE EXCEPTION 'Checkout financial/customer facts cannot change' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END $$;

        ALTER TABLE bookings DROP COLUMN reservation_id;
        CREATE UNIQUE INDEX uq_pending_user_show_booking
            ON bookings (user_id, showtime_id)
            WHERE booking_status = 'PENDING';
        ALTER TABLE checkout_snapshots DROP COLUMN reservation_id;

        ALTER TABLE booking_payment_receipts DISABLE TRIGGER payment_receipt_immutable;
        UPDATE booking_payment_receipts
        SET result = (result::jsonb - 'reservation_id')::json
        WHERE result::jsonb ? 'reservation_id';
        ALTER TABLE booking_payment_receipts ENABLE TRIGGER payment_receipt_immutable;

        DROP TRIGGER IF EXISTS reservation_guard ON reservations;
        DROP FUNCTION IF EXISTS reservation_guard();
        DROP TABLE reservations;
        """
    )


def downgrade():
    raise RuntimeError("Do not restore reservations or booking_sales_gates")
