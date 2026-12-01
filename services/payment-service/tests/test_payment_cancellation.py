from sqlalchemy import select
from sqlmodel import Session

from booking_service import reservations
from booking_service.models import Booking, Reservation, SeatStatus, Ticket
from booking_service.models.payment_saga import PaymentReceipt
from cinema_platform.events import OutboxRecord
from payment_service.models import Payment, ProviderResult
from test_saga import AUTH, deliver, new_order, pair, signed, start


def test_late_capture_after_cancellation_needs_reconciliation(pair):
    booking_id = new_order(pair)
    callback = signed(pair, start(pair, booking_id))
    pair.state["permissions"] = ["bookings.manage", "reports.view"]
    cancel_path = f"/bookings/{booking_id}/payment-status"
    cancel_params = {"payment_status": "CANCELLED"}
    cancelled = pair.bc.patch(cancel_path, headers=AUTH, params=cancel_params)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["bookingStatus"] == "CANCELLED"

    with Session(pair.book) as db:
        old_reservation = db.get(Booking, booking_id).reservation_id
        assert db.get(Reservation, old_reservation).status == "RELEASED"
        new_reservation = reservations.hold(db, 1, [1, 2], 2)[0]["reservation_id"]

    assert pair.bc.get("/payment/vnpay-ipn", params=callback).status_code == 410
    captured = pair.pc.get("/payment/vnpay-ipn", params=callback)
    assert captured.status_code == 200 and captured.json()["RspCode"] == "00", captured.text
    result = deliver(pair)
    assert result.data["outcome"] == "REJECTED"
    assert result.data["reason"] == "RESERVATION_EXPIRED"
    payment_id = result.data["payment_id"]

    with Session(pair.book) as db:
        booking = db.get(Booking, booking_id)
        assert (booking.booking_status, booking.payment_status) == ("CANCELLED", "PAID")
        assert db.get(Reservation, old_reservation).status == "RELEASED"
        assert db.get(Reservation, new_reservation).status == "ACTIVE"
        held_seats = {
            (seat.seat_id, seat.status, seat.reservation_id, seat.hold_by_user_id)
            for seat in db.scalars(select(SeatStatus))
        }
        assert held_seats == {
            (1, "HOLD", new_reservation, 2),
            (2, "HOLD", new_reservation, 2),
        }
        receipt = db.get(PaymentReceipt, payment_id)
        assert receipt.outcome == "REJECTED" and receipt.result == result.data
        cancelled_tickets = list(db.scalars(select(Ticket).where(Ticket.booking_id == booking_id)))
        assert len(cancelled_tickets) == 2 and all(t.status == "CANCELLED" and t.ticket_code is None for t in cancelled_tickets)
        booking_events = select(OutboxRecord.event_type).where(
            OutboxRecord.aggregate_id == f"booking:{booking_id}"
        )
        assert list(db.scalars(booking_events)) == ["CheckoutCreated.v1"]

    with Session(pair.pay) as db:
        payment = db.get(Payment, payment_id)
        assert payment.status == "PAID"
        assert payment.transaction_ref == callback["vnp_TransactionNo"]
        evidence = db.scalars(select(ProviderResult).where(ProviderResult.payment_id == payment_id)).one()
        assert evidence.success and evidence.transaction_ref == payment.transaction_ref

    status = pair.pc.get(f"/payment/status/{booking_id}", headers=AUTH).json()
    assert status["provider_status"] == "PAID"
    assert status["fulfillment_status"] == "REQUIRES_REVIEW"
    assert status["requires_review"]
    cases = pair.pc.get("/admin/payment-reconciliation", headers=AUTH).json()["items"]
    assert len(cases) == 1
    assert cases[0]["booking_id"] == booking_id
    assert cases[0]["status"] == "OPEN"
    assert cases[0]["reason"] == "BOOKING_REJECTED"
    assert cases[0]["reference"] == "RESERVATION_EXPIRED"
    assert cases[0]["confirmation"] == "REJECTED"


def test_staff_cannot_cancel_paid_booking(pair):
    booking_id = new_order(pair)
    callback = signed(pair, start(pair, booking_id))
    assert pair.pc.get("/payment/vnpay-ipn", params=callback).json()["RspCode"] == "00"
    assert deliver(pair).data["outcome"] == "CONFIRMED"

    pair.state["permissions"] = ["bookings.manage"]
    response = pair.bc.patch(
        f"/bookings/{booking_id}/payment-status",
        headers=AUTH,
        params={"payment_status": "FAILED"},
    )
    assert response.status_code == 409
    with Session(pair.book) as db:
        booking = db.get(Booking, booking_id)
        assert (booking.booking_status, booking.payment_status) == ("CONFIRMED", "PAID")
        assert db.get(Reservation, booking.reservation_id).status == "CONFIRMED"
        assert {seat.status for seat in db.scalars(select(SeatStatus))} == {"BOOKED"}
        assert len(list(db.scalars(select(Ticket).where(Ticket.status == "ISSUED")))) == 2
