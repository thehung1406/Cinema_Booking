"""Merge booking_details into tickets so one Ticket entity spans the booking lifecycle."""

from alembic import op

revision = "booking_007"
down_revision = "booking_006"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        DROP TRIGGER IF EXISTS validate_ticket ON tickets;
        DROP TRIGGER IF EXISTS reporting_dirty ON tickets;
        DROP TRIGGER IF EXISTS validate_booking_seat ON booking_details;
        DROP TRIGGER IF EXISTS detail_snapshot_immutable ON booking_details;
        DROP TRIGGER IF EXISTS detail_reservation ON booking_details;
        DROP TRIGGER IF EXISTS reporting_dirty ON booking_details;

        ALTER TABLE tickets
            ADD COLUMN booking_id INTEGER,
            ADD COLUMN seat_id INTEGER,
            ADD COLUMN price NUMERIC(12, 2);
        ALTER TABLE tickets
            ALTER COLUMN ticket_code DROP NOT NULL,
            ALTER COLUMN issued_at DROP NOT NULL;
        ALTER TABLE tickets DROP CONSTRAINT ck_ticket_status;
        ALTER TABLE tickets
            ADD CONSTRAINT ck_ticket_status
            CHECK (status IN ('PENDING', 'ISSUED', 'USED', 'CANCELLED'));

        UPDATE tickets t
        SET booking_id = d.booking_id,
            seat_id = d.seat_id,
            price = d.price
        FROM booking_details d
        WHERE d.id = t.booking_detail_id;

        INSERT INTO tickets (
            booking_detail_id, booking_id, seat_id, price,
            ticket_code, status, issued_at, used_at
        )
        SELECT d.id, d.booking_id, d.seat_id, d.price,
               NULL,
               CASE WHEN b.booking_status = 'PENDING' THEN 'PENDING' ELSE 'CANCELLED' END,
               NULL,
               NULL
        FROM booking_details d
        JOIN bookings b ON b.id = d.booking_id
        WHERE NOT EXISTS (SELECT 1 FROM tickets t WHERE t.booking_detail_id = d.id)
        ORDER BY d.id;

        DO $$
        DECLARE
            detail_count bigint;
            ticket_count bigint;
            unmatched_count bigint;
        BEGIN
            SELECT count(*) INTO detail_count FROM booking_details;
            SELECT count(*) INTO ticket_count FROM tickets;
            SELECT count(*) INTO unmatched_count
            FROM booking_details d
            LEFT JOIN tickets t
              ON t.booking_id = d.booking_id
             AND t.seat_id = d.seat_id
             AND t.price = d.price
            WHERE t.id IS NULL;
            IF ticket_count <> detail_count OR unmatched_count <> 0 THEN
                RAISE EXCEPTION 'Ticket backfill mismatch: details=%, tickets=%, unmatched=%',
                    detail_count, ticket_count, unmatched_count;
            END IF;
        END $$;

        ALTER TABLE tickets
            ALTER COLUMN booking_id SET NOT NULL,
            ALTER COLUMN seat_id SET NOT NULL,
            ALTER COLUMN price SET NOT NULL;
        ALTER TABLE tickets
            ADD CONSTRAINT tickets_booking_id_fkey
                FOREIGN KEY (booking_id) REFERENCES bookings (id) ON DELETE RESTRICT,
            ADD CONSTRAINT uq_ticket_booking_seat
                UNIQUE (booking_id, seat_id),
            ADD CONSTRAINT ck_ticket_price
                CHECK (price >= 0),
            ADD CONSTRAINT ck_ticket_issued_code
                CHECK (
                    (status IN ('ISSUED', 'USED') AND ticket_code IS NOT NULL AND issued_at IS NOT NULL)
                    OR (status = 'PENDING' AND ticket_code IS NULL AND issued_at IS NULL)
                    OR (status = 'CANCELLED' AND (ticket_code IS NULL) = (issued_at IS NULL))
                );
        CREATE INDEX ix_tickets_booking_id ON tickets (booking_id);
        CREATE INDEX ix_tickets_seat_id ON tickets (seat_id);
        """
    )

    op.execute(
        r"""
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
                   'film_id', c.film_id, 'theater_id', c.theater_id, 'show_date', c.show_date,
                   'status', c.status, 'active_seat_ids', COALESCE((
                       SELECT jsonb_agg((s->>'id')::int ORDER BY (s->>'id')::int)
                       FROM jsonb_array_elements(c.snapshot::jsonb->'seats') s
                       WHERE s->>'status' = 'ACTIVE'
                   ), '[]'::jsonb)) FROM booking_sales_configurations c
        UNION ALL
        SELECT 'gate', showtime_id::text, jsonb_build_object('showtime_id', showtime_id,
            'sales_version', sales_version) FROM booking_sales_gates
        UNION ALL
        SELECT 'booked_seats', showtime_id::text, jsonb_build_object('showtime_id', showtime_id,
            'seat_ids', jsonb_agg(seat_id ORDER BY seat_id))
        FROM seat_status WHERE status = 'BOOKED' GROUP BY showtime_id;
        """
    )

    op.execute(
        """
        ALTER TABLE tickets DROP COLUMN booking_detail_id;
        DROP TABLE booking_details;
        DROP FUNCTION IF EXISTS detail_reservation_guard();
        DROP FUNCTION IF EXISTS report_touch_booking_details();

        CREATE OR REPLACE FUNCTION cinema_validate_booking_seat() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE target_show integer; target_version integer; buyer integer; state text; payload jsonb;
                gate_version integer; gate_open boolean; seat jsonb;
        BEGIN
          state := 'service';
          IF TG_TABLE_NAME = 'tickets' THEN
            SELECT showtime_id, sales_version, user_id INTO target_show, target_version, buyer
            FROM bookings WHERE id = NEW.booking_id;
          ELSE
            target_show := NEW.showtime_id; target_version := NEW.sales_version;
          END IF;
          IF TG_TABLE_NAME = 'seat_status' THEN
            IF state = 'maintenance' AND NEW.status = 'HOLD' THEN
              RAISE EXCEPTION 'Cinema is frozen; no new or extended holds' USING ERRCODE = '23514';
            END IF;
          END IF;
          SELECT sales_version, is_open INTO gate_version, gate_open
          FROM booking_sales_gates WHERE showtime_id = target_show FOR UPDATE;
          IF NOT FOUND THEN RAISE EXCEPTION 'No acknowledged sales configuration' USING ERRCODE = '23514'; END IF;
          SELECT snapshot INTO payload
          FROM booking_sales_configurations WHERE showtime_id = target_show AND sales_version = target_version;
          IF payload IS NULL THEN RAISE EXCEPTION 'Unknown sales version' USING ERRCODE = '23514'; END IF;
          SELECT value INTO seat
          FROM jsonb_array_elements(payload->'seats') WHERE (value->>'id')::integer = NEW.seat_id;
          IF seat IS NULL THEN RAISE EXCEPTION 'Seat is not in published configuration' USING ERRCODE = '23514'; END IF;
          IF TG_TABLE_NAME = 'seat_status' THEN
            IF TG_OP = 'UPDATE' AND OLD.status = 'BOOKED' AND
               (NEW.seat_id, NEW.showtime_id, NEW.sales_version, NEW.status)
                 IS DISTINCT FROM (OLD.seat_id, OLD.showtime_id, OLD.sales_version, OLD.status) THEN
              RAISE EXCEPTION 'Booked sales reference is immutable' USING ERRCODE = '23514';
            END IF;
            IF NEW.status = 'HOLD' AND (NOT gate_open OR target_version <> gate_version OR seat->>'status' <> 'ACTIVE'
              OR NEW.hold_by_user_id IS NULL OR NEW.hold_expired_at IS NULL OR NEW.hold_expired_at <= CURRENT_TIMESTAMP
              OR payload->>'status' <> 'ACTIVE' OR payload->'room'->>'status' <> 'ACTIVE'
              OR ((payload->>'show_date')::date + (payload->>'start_time')::time) <= CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Ho_Chi_Minh') THEN
              RAISE EXCEPTION 'New holds are closed or have a stale sales version' USING ERRCODE = '23514';
            END IF;
            IF NEW.status = 'BOOKED' AND (TG_OP = 'INSERT' OR OLD.status <> 'BOOKED') THEN
              IF TG_OP = 'INSERT' OR OLD.status <> 'HOLD' OR OLD.hold_expired_at <= CURRENT_TIMESTAMP
                 OR OLD.sales_version IS DISTINCT FROM NEW.sales_version OR target_version <> gate_version THEN
                RAISE EXCEPTION 'Cannot book an expired or stale hold' USING ERRCODE = '23514';
              END IF;
            END IF;
          ELSE
            IF TG_OP = 'INSERT' AND (NEW.price <> (seat->>'price')::numeric OR NOT EXISTS (
              SELECT 1 FROM seat_status ss
              WHERE ss.showtime_id = target_show AND ss.seat_id = NEW.seat_id
                AND ss.sales_version = target_version AND ss.status = 'HOLD'
                AND ss.hold_by_user_id = buyer AND ss.hold_expired_at > CURRENT_TIMESTAMP
            )) THEN
              RAISE EXCEPTION 'Ticket requires published price and active owned hold' USING ERRCODE = '23514';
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
          PERFORM 1 FROM booking_sales_gates WHERE showtime_id = s_id FOR UPDATE;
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

        CREATE OR REPLACE FUNCTION ticket_reservation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF NOT EXISTS (
            SELECT 1 FROM bookings b
            JOIN seat_status s
              ON s.showtime_id = b.showtime_id AND s.seat_id = NEW.seat_id AND s.reservation_id = b.reservation_id
            WHERE b.id = NEW.booking_id
          ) THEN
            RAISE EXCEPTION 'Ticket belongs to another reservation' USING ERRCODE = '23514';
          END IF;
          RETURN NEW;
        END $$;

        CREATE OR REPLACE FUNCTION report_touch_tickets() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          -- Only touch when reporting_export's seats payload can actually change (avoids double-bump on PENDING -> CANCELLED).
          IF TG_OP <> 'UPDATE'
             OR (OLD.status IN ('ISSUED', 'USED')) IS DISTINCT FROM (NEW.status IN ('ISSUED', 'USED'))
             OR OLD.seat_id IS DISTINCT FROM NEW.seat_id
             OR OLD.booking_id IS DISTINCT FROM NEW.booking_id THEN
            PERFORM report_touch('booking', COALESCE(NEW.booking_id, OLD.booking_id)::text);
          END IF;
          RETURN COALESCE(NEW, OLD);
        END $$;

        DROP TRIGGER IF EXISTS validate_booking_seat ON tickets;
        CREATE TRIGGER validate_booking_seat
            BEFORE INSERT OR UPDATE ON tickets
            FOR EACH ROW EXECUTE FUNCTION cinema_validate_booking_seat();
        CREATE TRIGGER validate_ticket
            BEFORE INSERT OR UPDATE ON tickets
            FOR EACH ROW EXECUTE FUNCTION cinema_validate_ticket();
        DROP TRIGGER IF EXISTS ticket_snapshot_immutable ON tickets;
        CREATE TRIGGER ticket_snapshot_immutable
            BEFORE DELETE ON tickets
            FOR EACH ROW EXECUTE FUNCTION checkout_immutable();
        DROP TRIGGER IF EXISTS ticket_reservation ON tickets;
        CREATE TRIGGER ticket_reservation
            BEFORE INSERT ON tickets
            FOR EACH ROW EXECUTE FUNCTION ticket_reservation_guard();
        CREATE TRIGGER reporting_dirty
            AFTER INSERT OR UPDATE OR DELETE ON tickets
            FOR EACH ROW EXECUTE FUNCTION report_touch_tickets();
        """
    )


def downgrade():
    raise RuntimeError("Do not split merged tickets back into booking_details")
