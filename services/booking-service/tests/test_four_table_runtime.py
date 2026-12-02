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
    return booking_store, body


def create(engine, key='first'):
    with Session(engine) as db:
        reservations.hold(db, 1, [1], 1)
    body = BookingCreateRequest(userId=1, showtimeId=1, totalAmount='75000.00', paymentMethod='Online', seats=[dict(seat_id=1,price='0.01')])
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
    with Session(engine) as db:
        order = db.get(Booking, response['bookingId'])
        fact = require_checkout(db,order)
        event = capture(order.id, fact)
        receive(db,event)
        db.commit()
    def unavailable(*args, **kwargs):
        pytest.fail('Historical reads or payment replay called Cinema')
    monkeypatch.setattr(sales, '_read', unavailable)
    with Session(engine) as db:
        assert bookings.create(db,body,1,'first') == response
        receive(db,event.model_copy(update={'event_id': uuid4()}))
        db.commit()
        order = db.get(Booking,response['bookingId'])
        assert order.accepted_payment_id == 11
        assert order.booking_status == 'CONFIRMED'
        assert booking_detail(db,order)['seats'][0]['seat_name'] == 'A1'
        assert len(list(db.scalars(select(Ticket).where(Ticket.status=='ISSUED')))) == 1
        assert require_checkout(db,order).digest == fact.digest


def test_head_has_exactly_four_business_tables(live):
    tables=set(inspect(live[0]).get_table_names())
    infrastructure={'alembic_version','outbox_events','inbox_events','message_replay_audits',
        'report_dirty','report_source_facts','report_source_state','report_snapshots','report_snapshot_rows'}
    assert tables-infrastructure == {'bookings','tickets','booking_food_items','seat_status'}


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
    holds=reservations.showtime_holds(1,[1,2])
    assert list(holds)==[1] and holds[1][0]==1
