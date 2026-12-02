"""Move immutable order facts and payment results out of auxiliary tables."""
from uuid import NAMESPACE_URL, uuid5
from hashlib import sha256
import json
import re

from alembic import op
import sqlalchemy as sa

revision = 'booking_010'
down_revision = 'booking_009'
branch_labels = None
depends_on = None



def validate_receipt_result(receipt):
    # Frozen v1 shape; only reservation_id from pre-#115 history is tolerated.
    result=receipt['result']
    fields={'payment_id','booking_id','booking_version','checkout_digest','outcome','reason'}
    if (not isinstance(result,dict) or not fields<=set(result) or set(result)-fields-{'reservation_id'}
        or any(type(result[k]) is not int or result[k]<=0 for k in ('payment_id','booking_id','booking_version'))
        or not isinstance(result['checkout_digest'],str) or not re.fullmatch('[a-f0-9]{64}',result['checkout_digest'])
        or not isinstance(result['outcome'],str) or result['outcome'] not in {'CONFIRMED','REJECTED'}
        or not isinstance(result['reason'],str) or len(result['reason'])>100
        or any(result[k]!=receipt[k] for k in ('payment_id','booking_id','booking_version','outcome','reason'))):
        raise ValueError('Historical payment result conflicts with receipt')
    return result

def upgrade():
    conn = op.get_bind()
    # The deployment freezes all writers; also fence accidental concurrent migrations.
    conn.execute(sa.text('SELECT pg_advisory_xact_lock(78433268)'))
    for table in ('bookings', 'tickets', 'booking_food_items', 'seat_status', 'payments',
                  'checkout_snapshots', 'booking_idempotency', 'booking_payment_receipts',
                  'booking_sales_configurations'):
        conn.execute(sa.text(f'LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE'))
    if conn.execute(sa.text("SELECT EXISTS(SELECT 1 FROM payments) AND NOT EXISTS(SELECT 1 FROM payment_ownership WHERE id=1 AND owner='service')")).scalar_one():
        raise ValueError('Transfer legacy Payment ownership before removing its ledger')
    orders = list(conn.execute(sa.text('SELECT * FROM bookings ORDER BY id')).mappings())
    configs = {(r['showtime_id'], r['sales_version']): r for r in conn.execute(sa.text('SELECT * FROM booking_sales_configurations')).mappings()}
    checkouts = {r['booking_id']: r for r in conn.execute(sa.text('SELECT * FROM checkout_snapshots')).mappings()}
    keys = {}
    for row in conn.execute(sa.text('SELECT * FROM booking_idempotency')).mappings():
        if row['booking_id'] in keys:
            raise ValueError('Multiple idempotency keys cannot be merged into one booking')
        keys[row['booking_id']] = row
    tickets = list(conn.execute(sa.text('SELECT * FROM tickets ORDER BY id')).mappings())
    receipts = list(conn.execute(sa.text('SELECT * FROM booking_payment_receipts ORDER BY payment_id')).mappings())
    accepted = {}
    for receipt in receipts:
        if receipt['outcome'] == 'CONFIRMED':
            if receipt['booking_id'] in accepted:
                raise ValueError('Multiple accepted payments for one booking')
            accepted[receipt['booking_id']] = receipt['payment_id']
    facts = {}
    for order in orders:
        if order['booking_status']=='CONFIRMED' and order['id'] not in accepted:
            raise ValueError('Confirmed booking has no accepted payment evidence')
        config = configs.get((order['showtime_id'], order['sales_version']))
        checkout = checkouts.get(order['id'])
        if config is None or checkout is None:
            raise ValueError('Missing immutable sales history or checkout')
        from datetime import timedelta
        deadline = order['expires_at'] or order['booking_date'] + timedelta(minutes=10)
        if (checkout['amount'] != order['total_amount'] or checkout['currency'] != order['currency']
                or checkout['booking_version'] != order['booking_version'] or checkout['deadline'] != deadline):
            raise ValueError('Historical checkout does not match its booking')
        expected_digest = sha256(json.dumps(checkout['snapshot'], sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        if checkout['digest'] != expected_digest:
            raise ValueError('Historical checkout checksum does not match snapshot')
        key = keys.get(order['id'])
        if key and key['user_id'] != order['user_id']:
            raise ValueError('Idempotency owner does not match booking')
        snapshot = config['snapshot']
        if not snapshot.get('film', {}).get('title') or not snapshot.get('theater', {}).get('name') or not snapshot.get('room', {}).get('name'):
            raise ValueError('Incomplete historical sales snapshot')
        facts[order['id']] = dict(config=config, checkout=checkout, key=key, order=order)
    for ticket in tickets:
        fact = facts.get(ticket['booking_id'])
        if fact is None or not any(seat['id'] == ticket['seat_id'] for seat in fact['config']['snapshot']['seats']):
            raise ValueError('Missing historical ticket seat')
    for receipt in receipts:
        fact = facts.get(receipt['booking_id'])
        result = validate_receipt_result(receipt)
        if fact is None or result.get('payment_id') != receipt['payment_id'] or result.get('booking_id') != receipt['booking_id']:
            raise ValueError('Invalid historical payment result')
        if receipt['outcome']=='CONFIRMED' and (fact['order']['booking_status']!='CONFIRMED' or fact['order']['payment_status']!='PAID'):
            raise ValueError('Accepted payment requires a paid confirmed booking')
        if receipt['outcome'] == 'CONFIRMED' and (receipt['amount'] != fact['order']['total_amount'] or receipt['booking_version'] != fact['order']['booking_version'] or result.get('checkout_digest') != fact['checkout']['digest']):
            raise ValueError('Accepted payment does not match immutable checkout')
    for name, kind in (
        ('film_id', sa.Integer()), ('theater_id', sa.Integer()), ('theater_name', sa.String(100)),
        ('room_name', sa.String(50)), ('show_date', sa.Date()), ('start_time', sa.Time()),
        ('checkout_digest', sa.String(64)), ('idempotency_key', sa.String(128)),
        ('request_hash', sa.String(64)), ('accepted_payment_id', sa.Integer()),
    ):
        op.add_column('bookings', sa.Column(name, kind, nullable=True))
    op.add_column('tickets', sa.Column('seat_name', sa.String(10), nullable=True))
    op.add_column('tickets', sa.Column('seat_type', sa.String(30), nullable=True))
    op.execute('DROP TRIGGER booking_checkout ON bookings; DROP TRIGGER booking_sales_version ON bookings')
    op.execute('DROP TRIGGER validate_booking_seat ON tickets; DROP TRIGGER validate_ticket ON tickets; DROP TRIGGER validate_status_seat ON seat_status')
    for identifier, fact in facts.items():
        config, checkout, key = fact['config'], fact['checkout'], fact['key']
        conn.execute(sa.text('''UPDATE bookings SET film_id=:film_id,theater_id=:theater_id,
            theater_name=:theater_name,room_name=:room_name,show_date=:show_date,start_time=:start_time,
            checkout_digest=:digest,idempotency_key=:key,request_hash=:hash,accepted_payment_id=:payment,expires_at=:deadline
            WHERE id=:id'''), dict(id=identifier, film_id=config['film_id'], theater_id=config['theater_id'],
            theater_name=config['snapshot']['theater']['name'], room_name=config['snapshot']['room']['name'],
            show_date=config['show_date'], start_time=config['start_time'], digest=checkout['digest'],
            key=key['key'] if key else None, hash=key['request_hash'] if key else None, payment=accepted.get(identifier),deadline=checkout['deadline']))
    conn.execute(sa.text("UPDATE bookings b SET catalog_film_snapshot=c.snapshot->'film' FROM booking_sales_configurations c WHERE c.showtime_id=b.showtime_id AND c.sales_version=b.sales_version AND COALESCE(b.catalog_film_snapshot->>'title','')=''"))
    for ticket in tickets:
        seat = next(s for s in facts[ticket['booking_id']]['config']['snapshot']['seats'] if s['id'] == ticket['seat_id'])
        conn.execute(sa.text('UPDATE tickets SET seat_name=:name,seat_type=:type WHERE id=:id'),
                     dict(id=ticket['id'], name=seat['seat_name'], type=seat['seat_type']))
    from cinema_platform.events import EventEnvelope, OutboxRecord, InboxRecord, fingerprint
    for receipt in receipts:
        evidence_id = str(uuid5(NAMESPACE_URL, f"payment:{receipt['payment_id']}:capture"))
        checksum = fingerprint({'amount': format(receipt['amount'], '.2f'), 'currency': 'VND'})
        conn.execute(InboxRecord.__table__.insert().values(consumer='booking.capture.v1',
            event_id=evidence_id, payload_sha256=checksum, processed_at=receipt['created_at']))
        event_id = str(uuid5(NAMESPACE_URL, f"payment:{receipt['payment_id']}:PaymentBookingResult.v1"))
        existing = conn.execute(sa.text('SELECT * FROM outbox_events WHERE event_id=:id'), dict(id=event_id)).mappings().one_or_none()
        if existing is not None:
            envelope=EventEnvelope.model_validate(existing['payload'])
            identity=('PaymentBookingResult.v1',f"payment:{receipt['payment_id']}",1)
            if ((existing['event_type'],existing['aggregate_id'],existing['aggregate_version'])!=identity
                or (envelope.event_type,envelope.aggregate_id,envelope.aggregate_version)!=identity
                or str(envelope.event_id)!=event_id or envelope.producer!='booking'
                or envelope.correlation_id!=f"booking:{receipt['booking_id']}" or existing['destination']!='public'):
                raise ValueError('Existing payment outbox has conflicting identity')
            prior = {k:v for k,v in envelope.data.items() if k!='reservation_id'}
            expected = {k:v for k,v in receipt['result'].items() if k!='reservation_id'}
            if prior != expected:
                raise ValueError('Existing outbox conflicts with historical receipt')
            continue
        event = EventEnvelope(event_id=event_id, occurred_at=receipt['created_at'],
            event_type='PaymentBookingResult.v1', producer='booking',
            aggregate_id=f"payment:{receipt['payment_id']}", aggregate_version=1,
            correlation_id=f"booking:{receipt['booking_id']}", data=receipt['result'])
        conn.execute(OutboxRecord.__table__.insert().values(event_id=event_id,
            event_type=event.event_type, aggregate_id=event.aggregate_id, aggregate_version=1,
            payload=event.model_dump(mode='json'), destination='public', status='PUBLISHED',
            attempts=0, available_at=receipt['created_at'], published_at=receipt['created_at'], created_at=receipt['created_at']))
    for name in ('film_id', 'theater_id', 'theater_name', 'room_name', 'show_date', 'start_time', 'checkout_digest'):
        op.alter_column('bookings', name, nullable=False)
    op.alter_column('bookings','expires_at',nullable=False)
    op.alter_column('tickets', 'seat_name', nullable=False)
    op.alter_column('tickets', 'seat_type', nullable=False)
    op.create_check_constraint('ck_booking_checkout_digest','bookings',"checkout_digest ~ '^[a-f0-9]{64}$'")
    op.create_check_constraint('ck_booking_accepted_confirmation','bookings',"booking_status <> 'CONFIRMED' OR (payment_status = 'PAID' AND accepted_payment_id IS NOT NULL)")
    op.create_unique_constraint('uq_booking_user_idempotency', 'bookings', ['user_id', 'idempotency_key'])
    op.create_index('uq_booking_accepted_payment_id', 'bookings', ['accepted_payment_id'], unique=True,
                    postgresql_where=sa.text('accepted_payment_id IS NOT NULL'))
    op.execute("SELECT report_touch('config',showtime_id::text || ':' || sales_version::text) FROM booking_sales_configurations")
    op.execute('''CREATE OR REPLACE VIEW reporting_export AS
        SELECT 'booking'::text kind,b.id::text key,jsonb_build_object(
            'id',b.id,'showtime_id',b.showtime_id,'film_id',b.film_id,'theater_id',b.theater_id,
            'show_date',b.show_date,'total_amount',b.total_amount::text,'booking_status',b.booking_status,
            'payment_status',b.payment_status,'accepted_payment_id',b.accepted_payment_id,
            'accepted_checkout_version',CASE WHEN b.accepted_payment_id IS NOT NULL THEN b.booking_version END,
            'film_title',b.catalog_film_snapshot->>'title','seats',COALESCE((SELECT jsonb_agg(jsonb_build_object(
                'seat_id',t.seat_id,'valid_ticket',t.status IN ('ISSUED','USED'))) FROM tickets t WHERE t.booking_id=b.id),'[]'::jsonb)) payload
        FROM bookings b
        UNION ALL SELECT 'booked_seats',showtime_id::text,jsonb_build_object('showtime_id',showtime_id,
            'seat_ids',jsonb_agg(seat_id ORDER BY seat_id)) FROM seat_status WHERE status='BOOKED' GROUP BY showtime_id;
        SELECT report_touch('booking',id::text) FROM bookings;
        DROP FUNCTION booking_sales_version_guard();
    ''')
    for table in ('payments', 'payment_ownership', 'checkout_snapshots', 'booking_payment_receipts',
                  'booking_idempotency', 'booking_sales_configurations'):
        op.drop_table(table)
    op.drop_column('bookings', 'sales_version')
    op.drop_column('seat_status', 'sales_version')
    op.execute('''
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
    CREATE TRIGGER booking_checkout BEFORE INSERT OR UPDATE ON bookings FOR EACH ROW EXECUTE FUNCTION booking_checkout_guard();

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
    CREATE TRIGGER validate_booking_seat BEFORE INSERT OR UPDATE ON tickets FOR EACH ROW EXECUTE FUNCTION cinema_validate_booking_seat();
    CREATE TRIGGER validate_status_seat BEFORE INSERT OR UPDATE OR DELETE ON seat_status FOR EACH ROW EXECUTE FUNCTION cinema_validate_booking_seat();
    ''')
    op.execute('''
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
    ''')
    op.execute('''CREATE TRIGGER validate_ticket BEFORE INSERT OR UPDATE ON tickets FOR EACH ROW EXECUTE FUNCTION cinema_validate_ticket();
    CREATE FUNCTION payment_result_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
      IF OLD.event_type='PaymentBookingResult.v1' AND (TG_OP='DELETE' OR
        (NEW.payload::text,NEW.event_id,NEW.event_type,NEW.aggregate_id,NEW.aggregate_version)
        IS DISTINCT FROM (OLD.payload::text,OLD.event_id,OLD.event_type,OLD.aggregate_id,OLD.aggregate_version)) THEN
        RAISE EXCEPTION 'Payment result evidence is immutable' USING ERRCODE='23514';
      END IF;
      RETURN COALESCE(NEW,OLD);
    END $$;
    CREATE TRIGGER payment_result_immutable BEFORE UPDATE OR DELETE ON outbox_events
      FOR EACH ROW EXECUTE FUNCTION payment_result_immutable();
    ''')


def downgrade():
    raise RuntimeError('Historical auxiliary tables cannot be reconstructed; restore a coordinated backup')
