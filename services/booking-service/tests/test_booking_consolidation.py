"""Upgrade real historical rows, independently of the current runtime models."""
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from hashlib import sha256
import json

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import MetaData, Table, inspect, text
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError


REMOVED = {'payments', 'payment_ownership', 'checkout_snapshots', 'booking_payment_receipts',
           'booking_idempotency', 'booking_sales_configurations'}


def migration_config():
    return Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))


def seed_history(engine, *, corrupt=None):
    stamp = datetime.now(timezone.utc) - timedelta(days=2)
    seats = [dict(id=i, seat_name=f'A{i}', seat_type_id=1, seat_type='Historical VIP',
                  price='75000.00', status='ACTIVE') for i in range(1, 5)]
    snapshot = dict(showtime_id=1, sales_version=1, film_id=101, format_id=201,
                    film=dict(id=101, title='Historical film', catalog_version=1,
                              format_ids=[201], format_name='2D'),
                    theater=dict(id=301, name='Historical cinema', address='Test', city='Test'),
                    room=dict(id=401, theater_id=301, name='Historical room', capacity=4, status='ACTIVE'),
                    show_date=date.today().isoformat(), start_time='18:00:00', end_time='20:00:00',
                    status='ACTIVE', seat_count=4, seats=seats)
    metadata = MetaData()
    with engine.begin() as conn:
        tables = {name: Table(name, metadata, autoload_with=conn) for name in (
            'bookings', 'tickets', 'booking_food_items', 'checkout_snapshots',
            'booking_payment_receipts', 'booking_idempotency', 'booking_sales_configurations', 'seat_status')}
        # Manufacture an old, valid historical state; restore every guard before upgrading.
        for name in tables:
            conn.execute(text(f'ALTER TABLE {name} DISABLE TRIGGER USER'))
        conn.execute(tables['booking_sales_configurations'].insert().values(
            showtime_id=1, sales_version=1, digest='a' * 64, film_id=101, room_id=401,
            theater_id=301, show_date=date.today(), start_time=time(18), end_time=time(20),
            status='ACTIVE', snapshot=snapshot, imported_at=stamp, is_current=True, is_open=False))
        for i, status in enumerate(('PENDING', 'CONFIRMED', 'CANCELLED', 'EXPIRED'), 1):
            payload = dict(booking_id=i, booking_version=1, amount='75000.00', currency='VND',
                           deadline=(stamp + timedelta(minutes=10)).isoformat())
            conn.execute(tables['bookings'].insert().values(
                id=i, user_id=i, showtime_id=1, sales_version=1, booking_date=stamp,
                total_amount='75000.00', payment_method='Online', booking_status=status, booking_version=1, currency='VND',
                payment_status='PAID' if status == 'CONFIRMED' else 'PENDING',
                created_at=stamp, expires_at=stamp + timedelta(minutes=10),
                catalog_film_snapshot=snapshot['film'], customer_full_name='Customer',
                customer_email='history@example.test'))
            conn.execute(tables['tickets'].insert().values(
                id=i, booking_id=i, seat_id=99 if corrupt == 'seat' and i == 1 else i,
                price='75000.00', ticket_code='historical-ticket' if i == 2 else None,
                status='USED' if i == 2 else ('PENDING' if i == 1 else 'CANCELLED'),
                issued_at=stamp if i == 2 else None, used_at=stamp if i == 2 else None))
            conn.execute(tables['checkout_snapshots'].insert().values(
                booking_id=i, booking_version=1, amount='1.00' if corrupt == 'checkout' and i == 1 else '75000.00',
                currency='VND', deadline=stamp + timedelta(minutes=10), digest=('f'*64 if corrupt=='digest' and i==1 else sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()), snapshot=payload))
            conn.execute(tables['booking_idempotency'].insert().values(
                user_id=i, key=f'historical-{i}', request_hash='b' * 64, booking_id=i,
                response=dict(bookingId=i, bookingStatus='PENDING', paymentStatus='PENDING')))
        conn.execute(tables['seat_status'].insert().values(showtime_id=1, seat_id=2, status='BOOKED',
                                                          version=1, sales_version=1, created_at=stamp, updated_at=stamp))
        conn.execute(tables['booking_food_items'].insert().values(booking_id=2, food_item_id=501, name='Historical popcorn', category='SNACK', quantity=1, unit_price='10000.00', components=[]))
        for payment_id, outcome in ((71, 'CONFIRMED'), (72, 'REJECTED')):
            result = dict(payment_id=payment_id, booking_id=2, booking_version=1,
                          checkout_digest=conn.execute(sa.select(tables['checkout_snapshots'].c.digest).where(tables['checkout_snapshots'].c.booking_id==2)).scalar_one(), outcome=outcome,
                          reason='TICKETS_ISSUED' if outcome == 'CONFIRMED' else 'DUPLICATE_PAYMENT')
            conn.execute(tables['booking_payment_receipts'].insert().values(
                payment_id=payment_id, booking_id=2, booking_version=1, amount='75000.00',
                outcome=outcome, reason=result['reason'], result=result, created_at=stamp))
        if corrupt in {'result_outcome','result_reason','result_version','result_digest','accepted_state'}:
            if corrupt=='accepted_state':
                conn.execute(text("UPDATE bookings SET booking_status='CANCELLED' WHERE id=2"))
            else:
                field,value={'result_outcome':('outcome','REJECTED'),'result_reason':('reason','wrong'),
                    'result_version':('booking_version',2),'result_digest':('checkout_digest','invalid')}[corrupt]
                conn.execute(text("UPDATE booking_payment_receipts SET result=jsonb_set(CAST(result AS jsonb),ARRAY[:field],CAST(:value AS jsonb)) WHERE payment_id=71"),dict(field=field,value=json.dumps(value)))
        if corrupt in {'outbox_identity','outbox_row'}:
            from uuid import NAMESPACE_URL,uuid5
            from cinema_platform.events import EventEnvelope,OutboxRecord
            result=conn.execute(text('SELECT result FROM booking_payment_receipts WHERE payment_id=71')).scalar_one()
            event=EventEnvelope(event_id=uuid5(NAMESPACE_URL,'payment:71:PaymentBookingResult.v1'),
                event_type='PaymentBookingResult.v1',producer='payment' if corrupt=='outbox_identity' else 'booking',
                aggregate_id='payment:71',aggregate_version=1,correlation_id='booking:2',data=result)
            conn.execute(OutboxRecord.__table__.insert().values(event_id=str(event.event_id),event_type=event.event_type,
                aggregate_id='payment:999' if corrupt=='outbox_row' else event.aggregate_id,aggregate_version=1,
                payload=event.model_dump(mode='json'),destination='public',status='PUBLISHED',attempts=1,
                available_at=stamp,published_at=stamp,created_at=stamp))
        if corrupt == 'keys':
            conn.execute(tables['booking_idempotency'].insert().values(
                user_id=1, key='another-key', request_hash='b' * 64, booking_id=1, response={}))
        if corrupt=='config':
            conn.execute(text('DELETE FROM booking_sales_configurations'))
        if corrupt=='receipt':
            conn.execute(text("DELETE FROM booking_payment_receipts WHERE outcome='CONFIRMED'"))
        for name in tables:
            conn.execute(text(f'ALTER TABLE {name} ENABLE TRIGGER USER'))


@pytest.mark.parametrize('booking_store', ['booking_009'], indirect=True)
@pytest.mark.parametrize('legacy_outbox',[False,True])
def test_upgrade_preserves_historical_snapshots_and_payment_results(booking_store,legacy_outbox):
    seed_history(booking_store)
    if legacy_outbox:
        from uuid import NAMESPACE_URL,uuid5
        from cinema_platform.events import EventEnvelope,OutboxRecord
        with booking_store.begin() as conn:
            receipt=conn.execute(text('SELECT * FROM booking_payment_receipts WHERE payment_id=71')).mappings().one()
            event=EventEnvelope(event_id=uuid5(NAMESPACE_URL,'payment:71:PaymentBookingResult.v1'),
                event_type='PaymentBookingResult.v1',producer='booking',aggregate_id='payment:71',
                aggregate_version=1,correlation_id='booking:2',data={**receipt['result'],'reservation_id':str(uuid5(NAMESPACE_URL,'old-reservation'))})
            original_event=event.model_dump(mode='json')
            conn.execute(OutboxRecord.__table__.insert().values(event_id=str(event.event_id),
                event_type=event.event_type,aggregate_id=event.aggregate_id,aggregate_version=1,
                payload=original_event,destination='public',status='PUBLISHED',attempts=1,
                available_at=receipt['created_at'],published_at=receipt['created_at'],created_at=receipt['created_at']))
    with booking_store.connect() as conn:
        original_digests=list(conn.execute(text('SELECT digest FROM checkout_snapshots ORDER BY booking_id')).scalars())
    command.upgrade(migration_config(), 'booking_010')
    with booking_store.connect() as conn:
        names = set(inspect(conn).get_table_names())
        assert not names.intersection(REMOVED)
        assert {'bookings', 'tickets', 'booking_food_items', 'seat_status'} <= names
        rows = conn.execute(text('SELECT * FROM bookings ORDER BY id')).mappings().all()
        assert len(rows) == 4
        assert [row['checkout_digest'] for row in rows] == original_digests
        assert rows[1]['accepted_payment_id'] == 71
        assert rows[0]['idempotency_key'] == 'historical-1'
        assert rows[0]['request_hash'] == 'b' * 64
        assert all(row['film_id'] == 101 and row['theater_name'] == 'Historical cinema'
                   and row['room_name'] == 'Historical room' for row in rows)
        tickets = conn.execute(text('SELECT * FROM tickets ORDER BY id')).mappings().all()
        assert [ticket['seat_name'] for ticket in tickets] == ['A1', 'A2', 'A3', 'A4']
        assert all(ticket['seat_type'] == 'Historical VIP' for ticket in tickets)
        assert tickets[1]['ticket_code'] == 'historical-ticket' and tickets[1]['used_at'] is not None
        assert conn.execute(text('SELECT name FROM booking_food_items WHERE booking_id=2')).scalar_one() == 'Historical popcorn'
        results = conn.execute(text("SELECT payload,status FROM outbox_events WHERE event_type='PaymentBookingResult.v1' ORDER BY aggregate_id")).all()
        assert [row.payload['data']['outcome'] for row in results] == ['CONFIRMED', 'REJECTED']
        assert all(row.status == 'PUBLISHED' for row in results)
        if legacy_outbox: assert results[0].payload==original_event
        from cinema_platform.events import fingerprint
        hashes = list(conn.execute(text("SELECT payload_sha256 FROM inbox_events WHERE consumer='booking.capture.v1'")).scalars())
        assert hashes == [fingerprint({'amount': '75000.00', 'currency': 'VND'})] * 2


@pytest.mark.parametrize('booking_store', ['booking_009'], indirect=True)
@pytest.mark.parametrize('corrupt', ['seat', 'checkout', 'keys', 'digest', 'config', 'receipt','result_outcome','result_reason','result_version','result_digest','accepted_state','outbox_identity','outbox_row'])
def test_upgrade_rejects_ambiguous_history_without_dropping_source(booking_store, corrupt):
    seed_history(booking_store, corrupt=corrupt)
    with pytest.raises((ValueError, DBAPIError)):
        command.upgrade(migration_config(), 'booking_010')
    with booking_store.connect() as conn:
        assert REMOVED <= set(inspect(conn).get_table_names())
        assert conn.execute(text('SELECT count(*) FROM bookings')).scalar_one() == 4
        assert conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == 'booking_009'


@pytest.mark.parametrize('booking_store',['booking_009'],indirect=True)
def test_null_legacy_deadline_is_normalized_for_replay_and_expiry(booking_store):
    seed_history(booking_store)
    with booking_store.begin() as conn:
        conn.execute(text('ALTER TABLE bookings DISABLE TRIGGER USER'))
        conn.execute(text('UPDATE bookings SET expires_at=NULL WHERE id=1'))
        conn.execute(text('ALTER TABLE bookings ENABLE TRIGGER USER'))
        deadline=conn.execute(text('SELECT deadline FROM checkout_snapshots WHERE booking_id=1')).scalar_one()
    command.upgrade(migration_config(),'booking_010')
    from sqlmodel import Session
    from booking_service.models import Booking
    from booking_service.bookings import creation_response
    from booking_service.reservations import expire_show
    with Session(booking_store) as db:
        legacy = dict(db.execute(text('SELECT * FROM bookings WHERE id=1')).mappings().one())
        order = Booking(**legacy)
        assert order.expires_at==deadline
        assert creation_response(db,order)['expiresAt']==deadline.isoformat()
        assert db.execute(text('SELECT expires_at<=clock_timestamp() FROM bookings WHERE id=1')).scalar_one()

    with booking_store.connect() as conn:
        row=dict(conn.execute(text('SELECT * FROM bookings WHERE id=1')).mappings().one())
    row.update(id=99,user_id=99,booking_status='PENDING',payment_status='PENDING',
        expires_at=None,idempotency_key=None,request_hash=None)
    with pytest.raises(DBAPIError),booking_store.begin() as conn:
        conn.execute(Table('bookings',MetaData(),autoload_with=conn).insert().values(**row))
