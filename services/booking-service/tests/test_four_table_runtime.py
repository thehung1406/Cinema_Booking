from booking_support import hold_token, count_live_holds, showtime_holds
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select
from sqlmodel import Session

from booking_service import bookings, reservations, sales
from booking_service.checkout import require_checkout
from booking_service.history import booking_detail
from booking_service.models import Booking, Ticket
from booking_service.schemas.booking import BookingCreateRequest
from cinema_platform.events import EventEnvelope


@pytest.fixture
def live(booking_store, monkeypatch):
    body = dict(showtime_id=1, film_id=101, format_id=201,
        film=dict(id=101, title='Original film', catalog_version=1, format_ids=[201], format_name='2D'),
        room=dict(id=1, theater_id=1, name='Original room', capacity=2, status='ACTIVE'),
        theater=dict(id=1, name='Original cinema', address='Test', city='Test'),
        show_date=(date.today()+timedelta(days=3)).isoformat(), start_time='18:00:00', end_time='20:00:00',
        status='ACTIVE', is_open=True, seat_count=2,
        seats=[dict(id=i, seat_name=f'A{i}', seat_type_id=1, seat_type='VIP', price='75000.00', status='ACTIVE') for i in (1,2)])
    monkeypatch.setattr(sales, '_read', lambda path, **params: body)
    monkeypatch.setattr(bookings, 'contact', lambda uid: SimpleNamespace(full_name='Test', email='test@example.test', phone=None))
    from booking_service.seat_inventory import sync_inventory
    with Session(booking_store) as db:
        sync_inventory(db, sales.configuration(db, 1))
        db.commit()
    return booking_store, body


def create(engine, key='first'):
    with Session(engine) as db:
        held = reservations.hold(db, 1, [1], 1)
    body = BookingCreateRequest(holdToken=held[0]["hold_token"], userId=1, showtimeId=1, totalAmount='75000.00', paymentMethod='Online', seats=[dict(seat_id=1,price='0.01')])
    with Session(engine) as db:
        return bookings.create(db, body, 1, key), body


def capture(order, checkout, payment_id=11):
    return EventEnvelope(event_type='PaymentCaptured.v1', producer='payment', aggregate_id=f'payment:{payment_id}',
        aggregate_version=1, correlation_id=f'booking:{order}', data=dict(payment_id=payment_id, booking_id=order,
        booking_version=1, checkout_digest=checkout.digest, amount=str(checkout.amount), currency='VND',
        transaction_ref=f'provider-{payment_id}', collected_at=datetime.now(timezone.utc).isoformat()))


def test_create_replay_confirm_and_read_without_cinema(live, monkeypatch):
    from booking_service.payment_saga import receive
    engine, config = live
    response, body = create(engine)
    config['seats'][0].update(price='90000.00',seat_name='Z9')
    config['theater']['name']='Changed cinema'
    def unavailable(*args, **kwargs):
        pytest.fail('Stored checkout, history or payment called Cinema')
    monkeypatch.setattr(sales, '_read', unavailable)
    with Session(engine) as db:
        order = db.get(Booking, response['bookingId'])
        fact = require_checkout(db,order)
        event = capture(order.id, fact)
        receive(db,event)
        db.commit()
    with Session(engine) as db:
        assert bookings.create(db,body,1,'first') == response
        receive(db,event.model_copy(update={'event_id': uuid4()}))
        db.commit()
        order = db.get(Booking,response['bookingId'])
        assert order.accepted_payment_id == 11
        assert order.booking_status == 'CONFIRMED'
        assert booking_detail(db,order)['seats'][0]['seat_name'] == 'A1'
        assert booking_detail(db,order)['seats'][0]['price'] == 75000
        assert booking_detail(db,order)['theaterName'] == 'Original cinema'
        assert len(list(db.scalars(select(Ticket).where(Ticket.status=='ISSUED')))) == 1
        assert require_checkout(db,order).digest == fact.digest


def test_expired_creation_replays_original_response_without_cinema(live,monkeypatch):
    engine,_=live
    response,body=create(engine)
    with Session(engine) as db:
        deadline=db.get(Booking,response['bookingId']).expires_at
        monkeypatch.setattr(reservations,'db_now',lambda db:deadline+timedelta(seconds=1))
        reservations.expire_show(db,1)
        db.commit()
        assert db.get(Booking,response['bookingId']).booking_status=='EXPIRED'
    monkeypatch.setattr(sales,'_read',lambda *a,**k:pytest.fail('Replay called Cinema'))
    with Session(engine) as db:
        assert bookings.create(db,body,1,'first')==response


def test_head_has_exactly_four_business_tables(live):
    from sqlalchemy import text
    tables=set(inspect(live[0]).get_table_names())
    infrastructure={'alembic_version','outbox_events','inbox_events','message_replay_audits'}
    assert tables-infrastructure == {'bookings','tickets','booking_food_items','seat_status'}
    with live[0].connect() as conn:
        definitions=conn.execute(text('''
            SELECT pg_get_functiondef(p.oid) FROM pg_trigger t
            JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_proc p ON p.oid=t.tgfoid WHERE NOT t.tgisinternal AND n.nspname=current_schema()
            UNION ALL SELECT definition FROM pg_views WHERE schemaname=current_schema()
        ''')).scalars().all()
    removed=('payments','checkout_snapshots','booking_payment_receipts','booking_idempotency',
             'booking_sales_configurations','payment_ownership','report_touch','reporting_export')
    assert not any(name in definition for definition in definitions for name in removed)


@pytest.mark.parametrize('sql', [
    "UPDATE bookings SET total_amount=1",
    "UPDATE bookings SET theater_name='changed'",
    "UPDATE bookings SET checkout_digest=repeat('f',64)",
    "UPDATE tickets SET seat_name='Z9'",
    "UPDATE tickets SET seat_type='changed'",
    "UPDATE tickets SET price=1",
    'DELETE FROM tickets',
])
def test_checkout_and_ticket_facts_are_immutable(live,sql):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    engine,_=live
    create(engine)
    with engine.begin() as conn, pytest.raises(DBAPIError):
        conn.execute(text(sql))


def test_second_payment_cannot_issue_another_ticket_or_replace_accepted_payment(live):
    from booking_service.payment_saga import receive, payment_result
    engine,_=live
    response,_=create(engine)
    with Session(engine) as db:
        order=db.get(Booking,response['bookingId'])
        checkout=require_checkout(db,order)
        receive(db,capture(order.id,checkout,11))
        db.commit()
        receive(db,capture(order.id,checkout,12))
        db.commit()
        assert payment_result(db,12)['reason']=='DUPLICATE_PAYMENT'
        assert db.get(Booking,order.id).accepted_payment_id==11
        assert len(list(db.scalars(select(Ticket).where(Ticket.status=='ISSUED'))))==1


def test_payment_result_and_booked_seat_are_permanent(live):
    from booking_service.payment_saga import receive
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    engine,_=live
    response,_=create(engine)
    with Session(engine) as db:
        order=db.get(Booking,response['bookingId'])
        receive(db,capture(order.id,require_checkout(db,order)))
        db.commit()
    for sql in ("DELETE FROM outbox_events WHERE event_type='PaymentBookingResult.v1'",
                "UPDATE outbox_events SET payload='{}' WHERE event_type='PaymentBookingResult.v1'",
                "UPDATE bookings SET accepted_payment_id=99",'DELETE FROM seat_status',
                "UPDATE seat_status SET status='AVAILABLE'"):
        with engine.begin() as conn, pytest.raises(DBAPIError):
            conn.execute(text(sql))


@pytest.mark.parametrize('change',['closed','price','outage'])
def test_hold_revalidation_releases_only_new_seats(live,monkeypatch,change):
    import copy
    from fastapi import HTTPException
    engine,config=live
    with Session(engine) as db: reservations.hold(db,1,[1],1)
    calls=0
    def read(*args,**kwargs):
        nonlocal calls
        calls+=1
        changed=copy.deepcopy(config)
        if calls>1:
            if change=='outage': raise HTTPException(503,'Cinema unavailable')
            if change=='closed': changed['is_open']=False
            if change=='price': changed['seats'][1]['price']='90000.00'
        return changed
    monkeypatch.setattr(sales,'_read',read)
    with Session(engine) as db,pytest.raises(HTTPException) as error:
        reservations.hold(db,1,[2],1)
    assert error.value.status_code==(503 if change=='outage' else 409)
    holds=showtime_holds(engine, 1,[1,2])
    assert list(holds)==[1] and holds[1][0]==1


@pytest.mark.parametrize('outcome',['commit','rollback','lock_timeout'])
def test_database_hold_waits_for_payment_and_rechecks_state(live,monkeypatch,outcome):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event
    from sqlalchemy.exc import DBAPIError
    from fastapi import HTTPException
    from booking_service import payment_saga
    from booking_service.config import settings
    import time as wall
    engine,_=live
    monkeypatch.setattr(settings,'hold_seconds',3)
    response,_=create(engine)
    with Session(engine) as db:
        fact=require_checkout(db,db.get(Booking,response['bookingId']))
    verified,resume,pre_read=Event(),Event(),Event()
    original=payment_saga.book_seats_pessimistic
    def paused(db,*args):
        booked = original(db,*args)
        verified.set()
        assert resume.wait(15)
        if outcome!='commit': raise RuntimeError('rollback capture')
        return booked
    monkeypatch.setattr(payment_saga,'book_seats_pessimistic',paused)
    def confirm():
        with Session(engine) as db,db.begin():
            payment_saga.receive(db,capture(response['bookingId'],fact))
    original_read=sales._read
    def read(*args,**kwargs):
        result=original_read(*args,**kwargs)
        pre_read.set()
        return result
    def hold():
        with Session(engine) as db:
            result=reservations.hold(db,1,[1],2)
            assert not db.in_transaction()
            return result
    with ThreadPoolExecutor(max_workers=2) as pool:
        capture_future=pool.submit(confirm)
        assert verified.wait(5)
        monkeypatch.setattr(settings,'hold_seconds',600)
        monkeypatch.setattr(sales,'_read',read)
        pending=pool.submit(hold)
        try:
            assert pre_read.wait(5)
            with pytest.raises(TimeoutError): pending.result(timeout=0.1)
            if outcome=='rollback':
                wall.sleep(max(0,(fact.deadline-datetime.now(timezone.utc)).total_seconds())+0.05)
            if outcome=='lock_timeout':
                with pytest.raises(DBAPIError) as error: pending.result(timeout=8)
                assert error.value.orig.pgcode=='55P03'
        finally:
            resume.set()
        if outcome=='commit':
            capture_future.result(timeout=5)
            with pytest.raises(HTTPException) as error: pending.result(timeout=5)
            assert error.value.status_code==409
        else:
            with pytest.raises(RuntimeError,match='rollback capture'): capture_future.result(timeout=5)
            if outcome=='rollback': assert pending.result(timeout=5)[0]['status']=='HOLD'


def test_initializer_runs_after_legacy_tables_are_removed(booking_store, monkeypatch):
    from booking_service import initialize
    from alembic.config import Config
    from pathlib import Path
    monkeypatch.setattr(initialize, 'Config', lambda _: Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini')))
    initialize.main()


def test_rejected_capture_replay_must_match_original_amount(live):
    from booking_service.payment_saga import receive
    engine, _ = live
    response, _ = create(engine)
    with Session(engine) as db:
        booking = db.get(Booking, response['bookingId'])
        event = capture(booking.id, require_checkout(db, booking))
        event = event.model_copy(update={'data': {**event.data, 'amount': '70000.00'}})
        receive(db, event)
        db.commit()
        receive(db, event.model_copy(update={'event_id': uuid4()}))
        db.commit()
        changed = event.model_copy(update={'event_id': uuid4(), 'data': {**event.data, 'amount': '75000.00'}})
        with pytest.raises(ValueError, match='Payment ID reused'):
            receive(db, changed)


def test_booking_tools_hide_started_showtimes(live, monkeypatch):
    from booking_service import facts
    engine, body = live
    body['show_date'] = '2000-01-01'
    for name in ('get_ticket_prices', 'get_seat_availability'):
        with Session(engine) as db:
            assert facts.tool(db, {'name': name, 'context': {'showtime_id': 1}}) == []
