from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import pytest
from fastapi import HTTPException
from sqlalchemy import event, select
from sqlmodel import Session
from booking_service import reservations, sales
from booking_service.models import SeatStatus
from booking_service.seat_inventory import sync_inventory, InventoryNotReadyError
from booking_service.worker import tick
from test_booking import ready


@pytest.fixture
def stock(ready):
    with Session(ready) as db:
        sync_inventory(db, sales.configuration(db, 1))
        db.commit()
    return ready


def test_hold_persists_and_adding_seats_does_not_extend_deadline(stock):
    with Session(stock) as db:
        first = reservations.hold(db, 1, [1], 1)[0]
        row = db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1))
        assert row.status == 'HOLD'
        assert row.hold_token == first['hold_token']
        second = reservations.hold(db, 1, [2], 1)[0]
        assert second['hold_token'] == first['hold_token']
        assert second['hold_expired_at'] == first['hold_expired_at']


def test_only_one_user_can_hold_a_seat(stock):
    def attempt(user):
        with Session(stock) as db:
            try:
                reservations.hold(db, 1, [1], user)
                return True
            except HTTPException as exc:
                assert exc.status_code == 409
                return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sum(pool.map(attempt, [1, 2])) == 1
    with Session(stock) as db:
        assert db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1)).status == 'HOLD'


def test_missing_inventory_is_not_inferred_or_inserted(ready):
    with Session(ready) as db:
        db.execute(__import__("sqlalchemy").delete(SeatStatus))
        db.commit()
        with pytest.raises(InventoryNotReadyError):
            reservations.availability(db, 1)
        with pytest.raises(InventoryNotReadyError):
            reservations.hold(db, 1, [1], 1)
        assert not list(db.scalars(select(SeatStatus)))


def test_conflicting_group_does_not_partially_hold(stock):
    with Session(stock) as db:
        row = db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 2))
        row.status = 'BOOKED'
        db.commit()
        with pytest.raises(HTTPException):
            reservations.hold(db, 1, [1, 2], 1)
        db.rollback()
        assert db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1)).status == 'AVAILABLE'


def test_expiry_worker_releases_holds_without_checkout(stock):
    with Session(stock) as db:
        reservations.hold(db, 1, [1], 1)
        row = db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1))
        row.hold_expired_at = reservations.now() - timedelta(seconds=1)
        db.commit()
    tick(stock)
    with Session(stock) as db:
        row = db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1))
        assert row.status == 'AVAILABLE'
        assert row.hold_token is None


def test_stale_release_cannot_release_new_hold_and_token_is_private(stock):
    with Session(stock) as db:
        old = reservations.hold(db, 1, [1], 1)[0]
        assert reservations.release(db, 1, [1], 1, hold_token=old['hold_token']) == 1
        new = reservations.hold(db, 1, [1], 1)[0]
        assert new['hold_token'] != old['hold_token']
        assert reservations.release(db, 1, [1], 1, hold_token=old['hold_token']) == 0
        assert reservations.availability(db, 1, user_id=1)[0]['hold_token'] == new['hold_token']
        assert reservations.availability(db, 1, user_id=2)[0]['hold_token'] is None


def test_provisional_group_cannot_checkout_or_be_reused(stock, monkeypatch):
    from threading import Event, current_thread
    from booking_service import bookings
    from test_booking import request
    paused, resume = Event(), Event()
    original = reservations.configuration
    calls = 0
    def configuration(*args, **kwargs):
        nonlocal calls
        result = original(*args, **kwargs)
        if current_thread().name.startswith('pending-hold'):
            calls += 1
            if calls == 2:
                paused.set()
                assert resume.wait(10)
        return result
    monkeypatch.setattr(reservations, 'configuration', configuration)
    def hold():
        with Session(stock) as db:
            return reservations.hold(db, 1, [1], 1)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='pending-hold') as pool:
        pending = pool.submit(hold)
        assert paused.wait(5)
        try:
            with Session(stock) as db:
                row = db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1))
                assert row.hold_attempt_id
                assert reservations.availability(db, 1, user_id=1)[0]['hold_token'] is None
                body = request(ids=[1], total=75000).model_copy(update={'holdToken': row.hold_token})
                with pytest.raises(HTTPException) as exc:
                    bookings.create(db, body, 1)
                assert exc.value.detail['code'] == 'SEAT_LOCK_BUSY'
                with pytest.raises(HTTPException) as exc:
                    reservations.hold(db, 1, [1], 1)
                assert exc.value.detail['code'] == 'SEAT_LOCK_BUSY'
        finally:
            resume.set()
        assert pending.result(timeout=5)[0]['status'] == 'HOLD'


def test_failed_revalidation_preserves_release_and_readded_seat(stock, monkeypatch):
    from threading import Event, current_thread
    paused, resume = Event(), Event()
    original = reservations.configuration
    calls = 0
    with Session(stock) as db:
        token = reservations.hold(db, 1, [1], 1)[0]['hold_token']
    def configuration(*args, **kwargs):
        nonlocal calls
        result = original(*args, **kwargs)
        if current_thread().name.startswith('old-attempt'):
            calls += 1
            if calls == 2:
                paused.set()
                assert resume.wait(10)
                raise HTTPException(503, 'Cinema unavailable')
        return result
    monkeypatch.setattr(reservations, 'configuration', configuration)
    def add():
        with Session(stock) as db:
            return reservations.hold(db, 1, [2], 1)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='old-attempt') as pool:
        pending = pool.submit(add)
        assert paused.wait(5)
        try:
            with Session(stock) as db:
                assert reservations.release(db, 1, [2], 1, hold_token=token) == 1
                assert reservations.hold(db, 1, [2], 1)[0]['hold_token'] == token
        finally:
            resume.set()
        with pytest.raises(HTTPException):
            pending.result(timeout=5)
    with Session(stock) as db:
        assert all(r.status == 'HOLD' and r.hold_token == token for r in db.scalars(select(SeatStatus)))


def test_finalize_rechecks_previously_held_requested_seat(stock, monkeypatch):
    from threading import Event, current_thread
    paused, resume = Event(), Event()
    original = reservations.configuration
    calls = 0
    with Session(stock) as db:
        token = reservations.hold(db, 1, [1], 1)[0]['hold_token']
    def configuration(*args, **kwargs):
        nonlocal calls
        result = original(*args, **kwargs)
        if current_thread().name.startswith('requested-seat'):
            calls += 1
            if calls == 2:
                paused.set()
                assert resume.wait(10)
        return result
    monkeypatch.setattr(reservations, 'configuration', configuration)
    def add():
        with Session(stock) as db:
            return reservations.hold(db, 1, [1, 2], 1)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='requested-seat') as pool:
        pending = pool.submit(add)
        assert paused.wait(5)
        try:
            with Session(stock) as db:
                assert reservations.release(db, 1, [1], 1, hold_token=token) == 1
        finally:
            resume.set()
        with pytest.raises(HTTPException):
            pending.result(timeout=5)
    with Session(stock) as db:
        assert all(r.status == 'AVAILABLE' for r in db.scalars(select(SeatStatus)))


def test_availability_is_read_only_and_hides_expired_holds(stock, monkeypatch):
    with Session(stock) as db:
        reservations.hold(db, 1, [1], 1)
        row = db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1))
        row.hold_expired_at = reservations.now() - timedelta(seconds=1)
        db.commit()
    monkeypatch.setattr(reservations.settings, 'writes_enabled', False)
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower().strip())

    event.listen(stock, 'before_cursor_execute', record)
    try:
        with Session(stock) as db:
            seats = reservations.availability(db, 1, user_id=1)
    finally:
        event.remove(stock, 'before_cursor_execute', record)
    seat_one = next(s for s in seats if s['seat_id'] == 1)
    assert seat_one['status'] == 'AVAILABLE'
    assert seat_one['hold_expired_at'] is None
    assert seat_one['is_held_by_me'] is False
    assert seat_one['hold_token'] is None
    assert not any('pg_advisory' in sql or 'for update' in sql or sql.startswith('update ') for sql in statements)
