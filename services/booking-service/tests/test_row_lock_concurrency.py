from concurrent.futures import ThreadPoolExecutor
from datetime import date, time, timedelta
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlmodel import Session

from booking_service import bookings, payment_saga, reservations, sales
from booking_service.checkout import require_checkout
from booking_service.legacy_sales import SalesSnapshot
from booking_service.models import Booking, SeatStatus, Ticket
from booking_service.seat_inventory import sync_inventory
from cinema_platform.events import EventEnvelope, OutboxRecord
from cinema_platform.payment_contracts import Captured
from test_booking import ready, request


@pytest.fixture
def four_seat_ready(booking_store, monkeypatch):
    item = SalesSnapshot(
        showtime_id=1, sales_version=1, film_id=2000001, format_id=2000002,
        film=dict(id=2000001, title="Concurrency Film", catalog_version=1, format_ids=[2000002], format_name="2D"),
        room=dict(id=2000003, theater_id=2000004, name="Room 1", capacity=10, status="ACTIVE"),
        theater=dict(id=2000004, name="Theater", address="Test", city="Test"),
        show_date=date.today() + timedelta(days=5), start_time=time(18), end_time=time(20),
        status="ACTIVE", seat_count=4,
        seats=[
            dict(id=i, seat_name=f"A{i}", seat_type_id=100, seat_type="Standard", price="75000.00", status="ACTIVE")
            for i in [1, 2, 3, 4]
        ],
    )
    wire = item.model_dump(mode="json")
    wire.pop("sales_version")
    wire["is_open"] = True

    def cinema_read(path, **params):
        if path == "":
            return dict(items=[wire], has_more=False, next_offset=None)
        if path != "/1":
            raise HTTPException(409, "Unknown showtime")
        return wire

    monkeypatch.setattr(sales, "_read", cinema_read)
    monkeypatch.setattr(
        "booking_service.bookings.contact",
        lambda uid: SimpleNamespace(full_name=f"User {uid}", email=f"u{uid}@example.test", phone=None),
    )
    with Session(booking_store) as db:
        sync_inventory(db, sales.configuration(db, 1))
        db.commit()
    monkeypatch.setattr(request, "engine", booking_store, raising=False)
    return booking_store


@pytest.mark.parametrize("idem_key", ["same-idem-key", None])
def test_concurrent_checkout_same_idempotency_key_replays_without_500(ready, idem_key):
    with Session(ready) as db:
        held = reservations.hold(db, 1, [1, 2], 1)
    body = request(user=1, ids=(1, 2), total=150000).model_copy(update={"holdToken": held[0]["hold_token"]})
    barrier = Barrier(2)

    def submit():
        with Session(ready) as db:
            barrier.wait(timeout=5)
            return bookings.create(db, body, 1, idem_key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(submit)
        f2 = pool.submit(submit)
        r1, r2 = f1.result(timeout=15), f2.result(timeout=15)

    assert r1 == r2
    with Session(ready) as db:
        assert len(list(db.scalars(select(Booking)))) == 1


def test_concurrent_checkout_same_user_showtime_different_keys_allows_one_pending(ready):
    with Session(ready) as db:
        held = reservations.hold(db, 1, [1, 2], 1)
    body = request(user=1, ids=(1, 2), total=150000).model_copy(update={"holdToken": held[0]["hold_token"]})
    barrier = Barrier(2)

    def submit(key):
        with Session(ready) as db:
            barrier.wait(timeout=5)
            try:
                return ("ok", bookings.create(db, body, 1, key))
            except HTTPException as exc:
                return ("err", exc.status_code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(submit, "key-alpha")
        f2 = pool.submit(submit, "key-beta")
        outcomes = [f1.result(timeout=15), f2.result(timeout=15)]

    oks = [v for kind, v in outcomes if kind == "ok"]
    errs = [v for kind, v in outcomes if kind == "err"]
    assert len(oks) == 1
    assert errs == [409]
    with Session(ready) as db:
        pending = list(db.scalars(select(Booking).where(Booking.booking_status == "PENDING")))
        assert len(pending) == 1


def test_expire_show_concurrent_with_checkout_and_payment_saga_no_deadlock(four_seat_ready):
    # Part 1: expire_show vs checkout on same showtime (expired HOLD on [3, 4], active HOLD on [1, 2])
    with Session(four_seat_ready) as db:
        reservations.hold(db, 1, [3, 4], 2)
        past = reservations.now() - timedelta(seconds=5)
        for s in db.scalars(select(SeatStatus).where(SeatStatus.seat_id.in_([3, 4]))):
            s.hold_expired_at = past
        db.commit()
        h1 = reservations.hold(db, 1, [1, 2], 1)
    body1 = request(user=1, ids=(1, 2), total=150000).model_copy(update={"holdToken": h1[0]["hold_token"]})

    barrier = Barrier(2)

    def run_expire():
        with Session(four_seat_ready) as db:
            barrier.wait(timeout=5)
            reservations.expire_show(db, 1)
            db.commit()

    def run_checkout():
        with Session(four_seat_ready) as db:
            barrier.wait(timeout=5)
            return bookings.create(db, body1, 1, "u1-live")

    with ThreadPoolExecutor(max_workers=2) as pool:
        fe = pool.submit(run_expire)
        fc = pool.submit(run_checkout)
        fe.result(timeout=15)
        created = fc.result(timeout=15)

    assert created["bookingId"] > 0
    with Session(four_seat_ready) as db:
        seats = {s.seat_id: s for s in db.scalars(select(SeatStatus).where(SeatStatus.showtime_id == 1))}
        assert seats[3].status == "AVAILABLE" and seats[4].status == "AVAILABLE"
        assert seats[1].status == "HOLD" and seats[2].status == "HOLD"

    # Part 2: expire_show vs payment_saga on the created booking
    with Session(four_seat_ready) as db:
        booking = db.get(Booking, created["bookingId"])
        checkout = require_checkout(db, booking)
        captured = Captured(
            payment_id=77,
            booking_id=booking.id,
            booking_version=checkout.booking_version,
            checkout_digest=checkout.digest,
            amount=checkout.amount,
            currency=checkout.currency,
            transaction_ref="race-tx-77",
            collected_at=reservations.now(),
        )
        ev = EventEnvelope(
            event_type="PaymentCaptured.v1",
            producer="payment",
            aggregate_id=f"payment:{captured.payment_id}",
            aggregate_version=1,
            correlation_id=f"booking:{booking.id}",
            data=captured.model_dump(mode="json"),
        )

    barrier2 = Barrier(2)

    def expire_worker():
        with Session(four_seat_ready) as db:
            barrier2.wait(timeout=5)
            reservations.expire_show(db, 1)
            db.commit()

    def saga_worker():
        with Session(four_seat_ready) as db, db.begin():
            barrier2.wait(timeout=5)
            payment_saga.receive(db, ev)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_exp = pool.submit(expire_worker)
        f_sag = pool.submit(saga_worker)
        f_exp.result(timeout=15)
        f_sag.result(timeout=15)

    with Session(four_seat_ready) as db:
        booking = db.get(Booking, created["bookingId"])
        tickets = list(db.scalars(select(Ticket).where(Ticket.booking_id == booking.id)))
        seats = {s.seat_id: s for s in db.scalars(select(SeatStatus).where(SeatStatus.seat_id.in_([1, 2])))}
        if booking.booking_status == "CONFIRMED":
            assert all(t.status == "ISSUED" for t in tickets)
            assert all(s.status == "BOOKED" for s in seats.values())
        else:
            assert booking.booking_status == "EXPIRED"
            assert all(t.status == "CANCELLED" for t in tickets)
            assert all(s.status == "AVAILABLE" for s in seats.values())


def test_release_races_with_checkout_never_leaves_pending_booking_without_hold(ready):
    for attempt_idx in range(5):
        with Session(ready) as db:
            # Clean previous round's state if needed
            for b in db.scalars(select(Booking).where(Booking.booking_status == "PENDING")):
                bookings.cancel(db, b.id, "CANCELLED")
            held = reservations.hold(db, 1, [1, 2], 1)
        token = held[0]["hold_token"]
        body = request(user=1, ids=(1, 2), total=150000).model_copy(update={"holdToken": token})
        barrier = Barrier(2)

        def do_checkout():
            with Session(ready) as db:
                barrier.wait(timeout=5)
                try:
                    return ("ok", bookings.create(db, body, 1, f"race-{attempt_idx}"))
                except HTTPException as exc:
                    return ("err", exc.status_code)

        def do_release():
            with Session(ready) as db:
                barrier.wait(timeout=5)
                try:
                    return ("ok", reservations.release(db, 1, [1, 2], 1, hold_token=token))
                except HTTPException as exc:
                    return ("err", exc.status_code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            fc = pool.submit(do_checkout)
            fr = pool.submit(do_release)
            c_res = fc.result(timeout=15)
            r_res = fr.result(timeout=15)

        with Session(ready) as db:
            pending = db.scalar(select(Booking).where(Booking.booking_status == "PENDING"))
            seats = list(db.scalars(select(SeatStatus).where(SeatStatus.showtime_id == 1)))
            if pending is not None:
                assert c_res[0] == "ok"
                assert r_res == ("err", 409)
                assert all(s.status == "HOLD" and s.hold_token == pending.hold_token for s in seats)
            else:
                assert r_res == ("ok", 2)
                assert c_res == ("err", 409)
                assert all(s.status == "AVAILABLE" for s in seats)


def test_concurrent_holds_same_user_never_create_two_tokens(ready):
    for _ in range(5):
        with Session(ready) as db:
            for row in db.scalars(select(SeatStatus).where(SeatStatus.showtime_id == 1)):
                if row.status == "HOLD":
                    reservations._clear_hold(row, reservations.now())
            db.commit()

        barrier = Barrier(2)

        def do_hold(seat_id):
            with Session(ready) as db:
                barrier.wait(timeout=5)
                try:
                    return ("ok", reservations.hold(db, 1, [seat_id], 1))
                except HTTPException as exc:
                    return ("err", exc.status_code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(do_hold, 1)
            f2 = pool.submit(do_hold, 2)
            r1 = f1.result(timeout=15)
            r2 = f2.result(timeout=15)

        assert all(kind == "ok" or val == 409 for kind, val in (r1, r2))
        with Session(ready) as db:
            held = list(db.scalars(select(SeatStatus).where(SeatStatus.status == "HOLD")))
            tokens = {row.hold_token for row in held}
            assert len(tokens) <= 1
            assert all(row.hold_attempt_id is None for row in held)


def test_no_advisory_locks_in_runtime_booking_payment_platform():
    root = Path(__file__).resolve().parents[3]
    booking_src = root / "services/booking-service/src/booking_service"
    targets = [p for p in booking_src.rglob("*.py") if p.name != "migrate.py"]
    targets.extend([
        root / "services/payment-service/src/payment_service/service.py",
        root / "services/payment-service/src/payment_service/worker.py",
        root / "services/payment-service/src/payment_service/reconcile.py",
        root / "services/payment-service/src/payment_service/router/api.py",
        root / "packages/python-platform/src/cinema_platform/consume.py",
    ])
    offenders = [str(p) for p in targets if "pg_advisory" in p.read_text(encoding="utf-8")]
    assert offenders == [], f"Unexpected pg_advisory in runtime files: {offenders}"
