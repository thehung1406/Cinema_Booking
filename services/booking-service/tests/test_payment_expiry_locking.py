from booking_support import hold_token, count_live_holds, showtime_holds
from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlmodel import Session

from booking_service import bookings, payment_saga, reservations
from booking_service.config import settings
from booking_service.models import Booking, SeatStatus, Ticket
from booking_service.checkout import require_checkout
from booking_support import run_during_expiry
from cinema_platform.events import EventEnvelope, OutboxRecord
from cinema_platform.payment_contracts import Captured
from test_booking import ready, request


@pytest.mark.parametrize("expired", [True, False], ids=["expired", "active"])
def test_payment_capture_waits_for_show_expiry(ready, monkeypatch, expired):
    monkeypatch.setattr(settings, "hold_seconds", 600)

    with Session(ready) as db:
        reservations.hold(db, 1, [1, 2], 1)
        order = bookings.create(db, request(), 1, "expiry-capture")
        booking_id = order["bookingId"]
        checkout = require_checkout(db,db.get(Booking,booking_id))
        deadline = checkout.deadline
        captured = Captured(
            payment_id=1,
            booking_id=booking_id,
            booking_version=checkout.booking_version,
            checkout_digest=checkout.digest,
            amount=checkout.amount,
            currency=checkout.currency,
            transaction_ref="expiry-capture",
            collected_at=reservations.now(),
        )
        seat_query = select(SeatStatus).where(SeatStatus.showtime_id == 1)

    capture = EventEnvelope(
        event_type="PaymentCaptured.v1",
        producer="payment",
        aggregate_id=f"payment:{captured.payment_id}",
        aggregate_version=1,
        correlation_id=f"booking:{booking_id}",
        data=captured.model_dump(mode="json"),
    )
    # Move the expiry clock independently so capture must see the committed booking status.
    expiry_time = deadline + timedelta(seconds=1 if expired else -1)
    monkeypatch.setattr(reservations, "db_now", lambda db: expiry_time)

    def receive_capture(db):
        received = payment_saga.receive(db, capture)
        db.commit()
        return received

    expired_count, received = run_during_expiry(ready, 1, receive_capture)
    assert expired_count == int(expired)
    assert received is True
    assert reservations.now() < deadline

    if expired:
        booking_status = "EXPIRED"
        outcome, reason = "REJECTED", "RESERVATION_EXPIRED"
        expected_tickets = [(1, "CANCELLED"), (2, "CANCELLED")]
        expected_events = {"CheckoutCreated.v1", "BookingExpired.v1"}
    else:
        booking_status = "CONFIRMED"
        outcome, reason = "CONFIRMED", "TICKETS_ISSUED"
        expected_tickets = [(1, "ISSUED"), (2, "ISSUED")]
        expected_events = {
            "CheckoutCreated.v1",
            "BookingConfirmed.v1",
            "BookingConfirmationEmailRequested.v1",
        }

    with Session(ready) as db:
        booking = db.get(Booking, booking_id)
        assert (booking.booking_status, booking.payment_status) == (booking_status, "PAID")
        seats = {seat.seat_id: seat for seat in db.scalars(seat_query)}
        if expired:
            assert all(s.status == "AVAILABLE" for s in seats.values())
        else:
            assert set(seats) == {1, 2}
            assert all(s.status == "BOOKED" and s.version == 2 for s in seats.values())
        assert count_live_holds(ready, 1) == 0
        tickets = db.execute(
            select(Ticket.seat_id, Ticket.status)
            .where(Ticket.booking_id == booking_id)
            .order_by(Ticket.seat_id)
        ).all()
        assert tickets == expected_tickets

        result = db.scalars(
            select(OutboxRecord).where(
                OutboxRecord.aggregate_id == capture.aggregate_id,
                OutboxRecord.event_type == "PaymentBookingResult.v1",
            )
        ).one()
        assert result.destination == "public"
        assert result.payload["data"] == {
            "payment_id": captured.payment_id,
            "booking_id": booking_id,
            "booking_version": captured.booking_version,
            "checkout_digest": captured.checkout_digest,
            "outcome": outcome,
            "reason": reason,
        }
        assert set(db.scalars(
            select(OutboxRecord.event_type).where(OutboxRecord.aggregate_id == capture.correlation_id)
        )) == expected_events


def test_release_waits_for_showtime_lock(ready):
    from concurrent.futures import Future, ThreadPoolExecutor
    from decimal import Decimal
    from time import monotonic, sleep
    from fastapi import HTTPException
    from booking_service import sales

    with Session(ready) as db:
        reservations.hold(db, 1, [1], 1)

    worker_pid = Future()

    def run_release():
        with Session(ready) as db:
            db.execute(text("SET LOCAL lock_timeout = '15s'"))
            worker_pid.set_result(db.scalar(text("SELECT pg_backend_pid()")))
            reservations.release(db, 1, [1], 1, hold_token=hold_token(db.get_bind(), 1))

    with ThreadPoolExecutor(max_workers=1) as pool, Session(ready) as checkout_db:
        with checkout_db.begin():
            checkout_db.execute(text("SET LOCAL lock_timeout = '15s'"))
            checkout_pid = checkout_db.scalar(text("SELECT pg_backend_pid()"))
            sales.lock_showtime(checkout_db, 1)
            worker = pool.submit(run_release)
            deadline = monotonic() + 10
            while monotonic() < deadline:
                if worker.done():
                    worker.result()
                    pytest.fail("release() finished without waiting for showtime lock")
                if worker_pid.done() and checkout_db.scalar(
                    text("SELECT :checkout_pid = ANY(pg_blocking_pids(:worker_pid))"),
                    {"checkout_pid": checkout_pid, "worker_pid": worker_pid.result()},
                ):
                    break
                sleep(0.01)
            else:
                pytest.fail("release() did not wait for showtime lock")
            checkout_db.add(
                Booking(
                    film_id=101,theater_id=1,theater_name="Cinema",room_name="Room",show_date=__import__("datetime").date.today(),start_time=__import__("datetime").time(18),checkout_digest="a"*64,
                    user_id=1,
                    hold_token=hold_token(ready),
                    showtime_id=1,

                    total_amount=Decimal("75000.00"),
                    payment_method="Online",
                    booking_status="PENDING",
                    payment_status="PENDING",
                    expires_at=reservations.now() + timedelta(minutes=10),
                )
            )
        with pytest.raises(HTTPException) as exc:
            worker.result(timeout=20)
        assert exc.value.status_code == 409
    assert count_live_holds(ready, 1) == 1
