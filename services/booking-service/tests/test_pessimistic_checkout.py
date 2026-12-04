from datetime import timedelta
from uuid import uuid4
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlmodel import Session
from cinema_platform.consume import RetryableEventError
from booking_service import bookings, reservations, sales, payment_saga
from booking_service.checkout import require_checkout
from booking_service.models import Booking, SeatStatus, Ticket
from test_booking import ready, request
from test_four_table_runtime import capture
from test_pessimistic_holds import stock


def checkout(db, *, key='test-checkout'):
    held = reservations.hold(db, 1, [1, 2], 1)
    body = request().model_copy(update={'holdToken': held[0]['hold_token']})
    response = bookings.create(db, body, 1, key)
    return body, response, held[0]


@pytest.mark.parametrize('key', ['explicit', None])
def test_payment_and_replay_are_atomic_without_cinema(stock, monkeypatch, key):
    with Session(stock) as db:
        body, response, held = checkout(db, key=key)
        booking = db.get(Booking, response['bookingId'])
        assert booking.expires_at == held['hold_expired_at']
        event = capture(booking.id, require_checkout(db, booking))
        monkeypatch.setattr(sales, '_read', lambda *a, **k: pytest.fail('Replay/payment called Cinema'))
        payment_saga.receive(db, event)
        db.commit()
        assert bookings.create(db, body, 1, key) == response
        payment_saga.receive(db, event.model_copy(update={'event_id': uuid4()}))
        db.commit()
        assert all(s.status == 'BOOKED' and s.hold_token is None for s in db.scalars(select(SeatStatus)))
        assert len(list(db.scalars(select(Ticket).where(Ticket.status == 'ISSUED')))) == 2


def test_cancel_releases_all_seats_immediately(stock):
    with Session(stock) as db:
        _, response, _ = checkout(db)
        bookings.cancel(db, response['bookingId'], 'FAILED')
        assert all(s.status == 'AVAILABLE' and s.hold_token is None for s in db.scalars(select(SeatStatus)))


def test_missing_payment_seat_is_retryable_and_does_not_confirm(stock):
    with Session(stock) as db:
        _, response, _ = checkout(db)
        booking = db.get(Booking, response['bookingId'])
        event = capture(booking.id, require_checkout(db, booking))
        row = db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1))
        db.delete(row)
        db.commit()
        with pytest.raises(RetryableEventError):
            payment_saga.receive(db, event)
        db.rollback()
        assert db.get(Booking, response['bookingId']).booking_status == 'PENDING'
        assert payment_saga.payment_result(db, 11) is None


def test_late_capture_cannot_take_reallocated_seat(stock, monkeypatch):
    with Session(stock) as db:
        _, response, held = checkout(db)
        booking = db.get(Booking, response['bookingId'])
        event = capture(booking.id, require_checkout(db, booking))
        stamp = held['hold_expired_at'] + timedelta(seconds=1)
        monkeypatch.setattr(reservations, 'db_now', lambda db: stamp)
        monkeypatch.setattr(payment_saga, 'db_now', lambda db: stamp)
        reservations.expire_show(db, 1)
        db.commit()
        new = reservations.hold(db, 1, [1], 2)[0]
        payment_saga.receive(db, event)
        db.commit()
        row = db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1))
        assert row.status == 'HOLD' and row.hold_token == new['hold_token']
        assert payment_saga.payment_result(db, 11)['outcome'] == 'REJECTED'


def test_wrong_token_and_new_checkout_without_token_are_rejected(stock):
    with Session(stock) as db:
        held = reservations.hold(db, 1, [1, 2], 1)
        for token, status in [(None, 422), (str(uuid4()), 409)]:
            with pytest.raises(HTTPException) as exc:
                bookings.create(db, request().model_copy(update={'holdToken': token}), 1)
            assert exc.value.status_code == status
        assert held[0]['hold_token']
