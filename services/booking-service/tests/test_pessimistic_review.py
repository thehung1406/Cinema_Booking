from datetime import timedelta
import pytest
from sqlalchemy import event, select, text
from sqlmodel import Session
from fastapi.testclient import TestClient
from cinema_platform.consume import RetryableEventError
from booking_service import bookings, reservations, sales, payment_saga, worker
from booking_service.config import Settings
from booking_service.main import create_app
from booking_service.models import SeatStatus, Booking
from booking_service.seat_inventory import InventoryNotReadyError
from test_booking import ready, request
from test_pessimistic_holds import stock
from test_pessimistic_checkout import checkout
from test_four_table_runtime import capture
from booking_service.checkout import require_checkout


def test_checkout_requires_unselected_inventory_too(stock):
    with Session(stock) as db:
        held = reservations.hold(db, 1, [1], 1)[0]
        db.delete(db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 2)))
        db.commit()
        body = request(ids=[1], total=75000).model_copy(update={'holdToken': held['hold_token']})
        with pytest.raises(InventoryNotReadyError):
            bookings.create(db, body, 1)
        db.rollback()
        assert not list(db.scalars(select(Booking)))


def test_rejected_capture_missing_inventory_is_retryable(stock):
    with Session(stock) as db:
        _, response, _ = checkout(db)
        booking = db.get(Booking, response['bookingId'])
        incoming = capture(booking.id, require_checkout(db, booking))
        incoming = incoming.model_copy(update={'data': dict(incoming.data, amount='1.00')})
        db.delete(db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1)))
        db.commit()
        with pytest.raises(RetryableEventError):
            payment_saga.receive(db, incoming)
        db.rollback()
        assert db.get(Booking, booking.id).booking_status == 'PENDING'


def test_checkout_uses_database_deadline_when_host_clock_is_ahead(stock, monkeypatch):
    with Session(stock) as db:
        held = reservations.hold(db, 1, [1, 2], 1)[0]
        monkeypatch.setattr(bookings, 'now', lambda: held['hold_expired_at'] + timedelta(days=1))
        body = request().model_copy(update={'holdToken': held['hold_token']})
        assert bookings.create(db, body, 1)['bookingId']


def test_ready_requires_hold_constraint(stock):
    with stock.begin() as conn:
        conn.execute(text('ALTER TABLE seat_status DROP CONSTRAINT ck_seat_hold_metadata'))
    with TestClient(create_app(Settings(writes_enabled=True), engine=stock)) as client:
        assert client.get('/health/ready').status_code == 503


def test_broken_show_does_not_starve_other_expirations(stock, monkeypatch):
    with Session(stock) as db:
        held = reservations.hold(db, 1, [1], 1)[0]
        row = db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1))
        row.hold_expired_at = reservations.now() - timedelta(seconds=1)
        db.add(SeatStatus(showtime_id=2, seat_id=1, status='HOLD', hold_by_user_id=1,
            hold_token=held['hold_token'], hold_expired_at=row.hold_expired_at,
            hold_configuration_digest='a' * 64))
        db.commit()
    original = worker.expire_show
    def expire(db, show_id):
        if show_id == 1:
            raise InventoryNotReadyError('repair required')
        return original(db, show_id)
    monkeypatch.setattr(worker, 'expire_show', expire)
    worker.tick(stock)
    with Session(stock) as db:
        assert db.scalar(select(SeatStatus).where(SeatStatus.showtime_id == 2)).status == 'AVAILABLE'


def test_payment_timeout_is_set_before_inbox_lock(stock):
    with Session(stock) as db:
        _, response, _ = checkout(db)
        incoming = capture(response['bookingId'], require_checkout(db, db.get(Booking, response['bookingId'])))
        statements = []
        def record(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement.lower())
        event.listen(stock, 'before_cursor_execute', record)
        try:
            payment_saga.receive(db, incoming)
            db.commit()
        finally:
            event.remove(stock, 'before_cursor_execute', record)
        timeout = next(i for i,s in enumerate(statements) if 'set local lock_timeout' in s)
        first_lock = next(
            i for i,s in enumerate(statements)
            if 'insert into inbox_events' in s or 'for update' in s
        )
        assert timeout < first_lock


def test_worker_cursor_progresses_past_a_full_batch_of_broken_shows(stock, monkeypatch):
    with Session(stock) as db:
        stamp = reservations.now() - timedelta(seconds=1)
        for show_id in range(1, 103):
            if show_id == 1:
                row = db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1))
            else:
                row = SeatStatus(showtime_id=show_id, seat_id=1)
                db.add(row)
            row.status, row.hold_by_user_id = 'HOLD', 1
            row.hold_token = '00000000-0000-0000-0000-000000000001'
            row.hold_expired_at, row.hold_configuration_digest = stamp, 'a' * 64
        db.commit()
    original = worker.expire_show
    def expire(db, show_id):
        if show_id < 102:
            raise InventoryNotReadyError('repair required')
        return original(db, show_id)
    monkeypatch.setattr(worker, 'expire_show', expire)
    cursor = [0]
    worker.tick(stock, cursor=cursor)
    assert cursor[0] == 100
    worker.tick(stock, cursor=cursor)
    with Session(stock) as db:
        assert db.scalar(select(SeatStatus).where(SeatStatus.showtime_id == 102)).status == 'AVAILABLE'
