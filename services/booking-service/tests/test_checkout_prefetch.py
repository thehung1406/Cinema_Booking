from booking_support import hold_token, count_live_holds, showtime_holds
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Event
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlmodel import Session

from booking_service import bookings, catalog, clients, food, reservations
from booking_service.models import Booking
from booking_service.schemas.food import FoodSelection
from cinema_platform.events import OutboxRecord
from test_booking import ready, request


@pytest.fixture
def dependencies(ready, monkeypatch):
    quote = {
        "id": str(uuid4()), "version": 1, "currency": "VND", "total": "25000.00",
        "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
        "lines": [dict(food_item_id=3, name="Combo", category="COMBO", quantity=1,
                       unit_price="25000.00", catalog_version=1, components=[])],
    }
    monkeypatch.setattr(catalog, "call", lambda *args, **kwargs: quote)
    monkeypatch.setattr(bookings, "contact", clients.contact)
    monkeypatch.setattr(clients, "call", lambda *args, **kwargs: [
        dict(id=1, full_name="Test", email="test@example.test", phone=None),
    ])
    return quote


def order():
    body = request(total=175000)
    body.foodItems = [FoodSelection(food_item_id=3, quantity=1)]
    return body


def assert_checkout_unlocked(engine, key):
    with Session(engine) as db:
        if key:
            assert db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key,2))"), {"key": "1:" + key})
        assert db.scalar(text("SELECT pg_try_advisory_xact_lock(7810, 1)"))


@pytest.mark.parametrize("dependency_name,key", [("catalog", "checkout"), ("identity", None)])
def test_checkout_dependencies_release_locks_and_outage_can_replay_concurrent_winner(
    ready, dependencies, monkeypatch, dependency_name, key
):
    module = catalog if dependency_name == "catalog" else clients
    call = module.call
    started, resume = Event(), Event()
    with Session(ready) as db:
        first_hold = reservations.hold(db, 1, [1, 2], 1)[0]["hold_expired_at"]
    body = order()

    def slow_checkout():
        with Session(ready) as checkout_db:
            assert checkout_db.get(Booking, 1) is None

            def fail_first(*args, **kwargs):
                if started.is_set():
                    return call(*args, **kwargs)
                assert not checkout_db.in_transaction()
                started.set()
                assert resume.wait(timeout=10)
                raise HTTPException(503, "Simulated dependency outage")

            monkeypatch.setattr(module, "call", fail_first)
            result = bookings.create(checkout_db, body, 1, key)
            assert not checkout_db.in_transaction()
            return result

    with ThreadPoolExecutor(max_workers=1) as pool:
        slow = pool.submit(slow_checkout)
        try:
            assert started.wait(timeout=10)
            assert_checkout_unlocked(ready, key)
            with Session(ready) as db:
                winner = bookings.create(db, body, 1, key)
                if key is None:
                    bookings.cancel(db, winner["bookingId"], "CANCELLED")
                    replacement = reservations.hold(db, 1, [1, 2], 1)[0]
                    assert replacement["hold_expired_at"] != first_hold
        finally:
            resume.set()
        assert slow.result(timeout=10) == winner

    with Session(ready) as db:
        assert len(db.scalars(select(Booking)).all()) == 1
        assert len(db.scalars(select(Booking).where(Booking.checkout_digest.is_not(None))).all()) == 1
        assert len(db.scalars(select(Booking).where(Booking.idempotency_key.is_not(None))).all()) == 1
        assert len(db.scalars(select(OutboxRecord).where(OutboxRecord.event_type == "CheckoutCreated.v1")).all()) == 1


@pytest.mark.parametrize("key", ["checkout", None])
def test_checkout_replays_and_digest_conflicts_without_dependencies(ready, dependencies, monkeypatch, key):
    with Session(ready) as db:
        reservations.hold(db, 1, [1, 2], 1)
        body = order()
        created = bookings.create(db, body, 1, key)

        def unexpected_call(*args, **kwargs):
            pytest.fail("Committed checkout replay called a dependency")

        monkeypatch.setattr(catalog, "call", unexpected_call)
        monkeypatch.setattr(clients, "call", unexpected_call)
        equivalent = body.model_copy(deep=True)
        equivalent.seats.reverse()
        equivalent.seats[0].price = 9
        assert bookings.create(db, equivalent, 1, key) == created
        changed = body.model_copy(update={"paymentMethod": "Other"})
        with pytest.raises(HTTPException) as error:
            bookings.create(db, changed, 1, key)
        assert error.value.status_code == 409
        assert not db.in_transaction()


def test_checkout_rejects_reheld_seats_with_new_deadline(ready, dependencies, monkeypatch):
    with Session(ready) as checkout_db:
        original_exp = reservations.hold(checkout_db, 1, [1, 2], 1)[0]["hold_expired_at"]
        contact = clients.call

        def replace_hold(*args, **kwargs):
            assert not checkout_db.in_transaction()
            assert_checkout_unlocked(ready, None)
            with Session(ready) as db:
                reservations.release(db, 1, [1, 2], 1, hold_token=hold_token(db.get_bind(), 1))
                new_exp = reservations.hold(db, 1, [1, 2], 1)[0]["hold_expired_at"]
                assert new_exp != original_exp
            return contact(*args, **kwargs)

        monkeypatch.setattr(clients, "call", replace_hold)
        with pytest.raises(HTTPException) as error:
            bookings.create(checkout_db, order(), 1)
        assert error.value.status_code == 409
        assert not checkout_db.in_transaction()

    with Session(ready) as db:
        assert count_live_holds(ready, 1) == 2
        assert not db.scalars(select(Booking)).all()
        assert not db.scalars(select(OutboxRecord)).all()


@pytest.mark.parametrize("dependency_name", ["catalog", "identity"])
def test_checkout_surfaces_outage_without_committing_anything(ready, dependencies, monkeypatch, dependency_name):
    module = catalog if dependency_name == "catalog" else clients
    with Session(ready) as db:
        reservations.hold(db, 1, [1, 2], 1)

        def fail(*args, **kwargs):
            assert not db.in_transaction()
            raise HTTPException(503, "Simulated dependency outage")

        monkeypatch.setattr(module, "call", fail)
        with pytest.raises(HTTPException) as error:
            bookings.create(db, order(), 1, "checkout")
        assert (error.value.status_code, error.value.detail) == (503, "Simulated dependency outage")
        assert not db.in_transaction()
        assert count_live_holds(ready, 1) == 2
        assert not db.scalars(select(Booking)).all()
        assert not db.scalars(select(Booking)).all()
        assert not db.scalars(select(OutboxRecord)).all()


@pytest.mark.parametrize("expired", ["hold", "quote"])
def test_checkout_revalidates_deadlines_after_dependencies(ready, dependencies, monkeypatch, expired):
    with Session(ready) as db:
        hold = reservations.hold(db, 1, [1, 2], 1)[0]
        contact = clients.call

        def advance_clock(*args, **kwargs):
            assert not db.in_transaction()
            if expired == "hold":
                future = hold["hold_expired_at"] + timedelta(seconds=1)
                monkeypatch.setattr(bookings, "now", lambda: future)
                monkeypatch.setattr(bookings, "db_now", lambda db: future)
                monkeypatch.setattr(reservations, "db_now", lambda db: future)
            else:
                future = datetime.fromisoformat(dependencies["expires_at"]) + timedelta(seconds=1)

                class FutureDatetime(datetime):
                    @classmethod
                    def now(cls, tz):
                        return future.astimezone(tz)

                monkeypatch.setattr(food, "datetime", FutureDatetime)
            return contact(*args, **kwargs)

        monkeypatch.setattr(clients, "call", advance_clock)
        with pytest.raises(HTTPException) as error:
            bookings.create(db, order(), 1, "expiry")
        assert error.value.status_code == 409
        detail = "Quote đã hết hạn" if expired == "quote" else "Giữ ghế đã hết hạn trong lúc checkout"
        assert error.value.detail == detail
        assert not db.in_transaction()
        assert not db.scalars(select(Booking)).all()
        assert not db.scalars(select(Booking)).all()
        assert not db.scalars(select(Booking)).all()
        assert not db.scalars(select(OutboxRecord)).all()
