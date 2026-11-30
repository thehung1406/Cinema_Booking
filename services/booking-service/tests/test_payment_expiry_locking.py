from datetime import timedelta

import pytest
from sqlalchemy import select, text
from sqlmodel import Session

from booking_service import bookings, payment_saga, reservations
from booking_service.config import settings
from booking_service.models import Booking, BookingDetail, Checkout, Reservation, SeatStatus, Ticket
from booking_service.models.payment_saga import PaymentReceipt
from booking_support import run_during_expiry
from cinema_platform.events import EventEnvelope, OutboxRecord
from cinema_platform.payment_contracts import Captured
from test_booking import ready, request


@pytest.mark.parametrize("expired", [True, False], ids=["expired", "active"])
def test_payment_capture_waits_for_show_expiry(ready, monkeypatch, expired):
    monkeypatch.setattr(settings, "hold_seconds", 600)
    with ready.begin() as conn:
        conn.execute(text("UPDATE payment_ownership SET owner='service' WHERE id=1"))

    with Session(ready) as db:
        reservation_id = reservations.hold(db, 1, [1, 2], 1)[0]["reservation_id"]
        order = bookings.create(db, request(reservation=reservation_id), 1, "expiry-capture")
        booking_id = order["bookingId"]
        checkout = db.get(Checkout, booking_id)
        deadline = checkout.deadline
        captured = Captured(
            payment_id=1,
            booking_id=booking_id,
            booking_version=checkout.booking_version,
            reservation_id=checkout.reservation_id,
            checkout_digest=checkout.digest,
            amount=checkout.amount,
            currency=checkout.currency,
            transaction_ref="expiry-capture",
            collected_at=payment_saga.now(),
        )
        seat_query = select(SeatStatus).where(SeatStatus.showtime_id == 1)
        held_versions = {seat.seat_id: seat.version for seat in db.scalars(seat_query)}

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
    monkeypatch.setattr(reservations, "now", lambda: expiry_time)

    def receive_capture(db):
        received = payment_saga.receive(db, capture)
        db.commit()
        return received

    expired_count, received = run_during_expiry(ready, 1, receive_capture)
    assert expired_count == int(expired)
    assert received is True
    assert payment_saga.now() < deadline

    if expired:
        booking_status, seat_status = "EXPIRED", "AVAILABLE"
        outcome, reason = "REJECTED", "RESERVATION_EXPIRED"
        expected_tickets = []
        expected_events = {"CheckoutCreated.v1", "BookingExpired.v1"}
    else:
        booking_status, seat_status = "CONFIRMED", "BOOKED"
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
        assert db.get(Reservation, reservation_id).status == booking_status
        seats = {seat.seat_id: seat for seat in db.scalars(seat_query)}
        assert set(seats) == set(held_versions) == {1, 2}
        for seat_id, seat in seats.items():
            assert (seat.status, seat.reservation_id) == (seat_status, reservation_id)
            assert seat.hold_by_user_id is None and seat.hold_expired_at is None
            assert seat.version == held_versions[seat_id] + 1
        tickets = db.execute(
            select(BookingDetail.seat_id, Ticket.status)
            .join(Ticket, Ticket.booking_detail_id == BookingDetail.id)
            .where(BookingDetail.booking_id == booking_id)
            .order_by(BookingDetail.seat_id)
        ).all()
        assert tickets == expected_tickets

        receipt = db.scalars(select(PaymentReceipt).where(PaymentReceipt.booking_id == booking_id)).one()
        assert (receipt.payment_id, receipt.amount) == (captured.payment_id, captured.amount)
        assert (receipt.outcome, receipt.reason) == (outcome, reason)
        result = db.scalars(
            select(OutboxRecord).where(
                OutboxRecord.aggregate_id == capture.aggregate_id,
                OutboxRecord.event_type == "PaymentBookingResult.v1",
            )
        ).one()
        assert result.destination == "public"
        assert result.payload["data"] == receipt.result == {
            "payment_id": captured.payment_id,
            "booking_id": booking_id,
            "booking_version": captured.booking_version,
            "reservation_id": reservation_id,
            "checkout_digest": captured.checkout_digest,
            "outcome": outcome,
            "reason": reason,
        }
        assert set(db.scalars(
            select(OutboxRecord.event_type).where(OutboxRecord.aggregate_id == capture.correlation_id)
        )) == expected_events
