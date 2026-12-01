from datetime import timedelta

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlmodel import Session

from booking_service import bookings, reservations
from booking_service.config import Settings
from booking_service.main import create_app
from booking_service.models import Booking, Reservation, SeatStatus, Ticket
from booking_support import run_during_expiry
from cinema_platform.events import OutboxRecord
from cinema_platform.reporting import materialize
from test_booking import ready, request


@pytest.fixture
def pending_order(ready):
    with Session(ready) as db:
        reservation_id = reservations.hold(db, 1, [1, 2], 1)[0]["reservation_id"]
        order = bookings.create(db, request(reservation=reservation_id), 1, "staff-cancel")
        return order["bookingId"], reservation_id


def booking_fact(engine, booking_id):
    materialize(engine, "booking")
    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT version, deleted, payload FROM report_source_facts "
                "WHERE kind='booking' AND key=:key"
            ),
            {"key": str(booking_id)},
        ).mappings().one()


@pytest.mark.parametrize("payment_status", ["CANCELLED", "FAILED"])
def test_staff_cancellation_releases_holds_and_updates_reporting(
    ready, pending_order, payment_status
):
    booking_id, reservation_id = pending_order
    before = booking_fact(ready, booking_id)
    assert before["payload"]["booking_status"] == "PENDING"
    with Session(ready) as db:
        held_versions = {seat.seat_id: seat.version for seat in db.scalars(select(SeatStatus))}

    principal = dict(user_id=2, role="USER", is_active=True, permissions=[])
    app = create_app(
        Settings(service_key="isolated-internal-service-key-32-characters-test-only", writes_enabled=True),
        engine=ready,
        auth_transport=httpx.MockTransport(lambda _: httpx.Response(200, json=principal)),
    )
    auth = {"Authorization": "Bearer isolated-token"}
    path = f"/bookings/{booking_id}/payment-status"
    params = {"payment_status": payment_status}
    with TestClient(app) as client:
        assert client.patch(path, headers=auth, params=params).status_code == 403
        principal["permissions"] = ["reviews.moderate"]
        assert client.patch(path, headers=auth, params=params).status_code == 403
        with Session(ready) as db:
            booking = db.get(Booking, booking_id)
            assert (booking.booking_status, booking.payment_status) == ("PENDING", "PENDING")
            assert db.get(Reservation, reservation_id).status == "CHECKOUT"
            seats = list(db.scalars(select(SeatStatus)))
            assert {seat.seat_id: seat.version for seat in seats} == held_versions
            for seat in seats:
                assert seat.status == "HOLD"
                assert seat.reservation_id == reservation_id
                assert seat.hold_by_user_id == booking.user_id

        principal["permissions"] = ["bookings.manage"]
        missing = client.patch("/bookings/99999/payment-status", headers=auth, params=params)
        assert missing.status_code == 404
        response = client.patch(path, headers=auth, params=params)
        assert response.status_code == 200, response.text
        assert response.json()["bookingStatus"] == "CANCELLED"
        assert response.json()["paymentStatus"] == payment_status

        different_status = "FAILED" if payment_status == "CANCELLED" else "CANCELLED"
        repeat = client.patch(path, headers=auth, params={"payment_status": different_status})
        assert repeat.status_code == 409

    with Session(ready) as db:
        booking = db.get(Booking, booking_id)
        assert (booking.booking_status, booking.payment_status) == ("CANCELLED", payment_status)
        assert db.get(Reservation, reservation_id).status == "RELEASED"
        for seat in db.scalars(select(SeatStatus)):
            assert seat.status == "AVAILABLE"
            assert seat.hold_by_user_id is None and seat.hold_expired_at is None
            assert seat.version == held_versions[seat.seat_id] + 1
        tickets = list(db.scalars(select(Ticket).where(Ticket.booking_id == booking_id)))
        assert len(tickets) == 2 and all(t.status == "CANCELLED" and t.ticket_code is None and t.issued_at is None for t in tickets)
        booking_events = select(OutboxRecord.event_type).where(
            OutboxRecord.aggregate_id == f"booking:{booking_id}"
        )
        assert list(db.scalars(booking_events)) == ["CheckoutCreated.v1"]

    after = booking_fact(ready, booking_id)
    assert after["version"] == before["version"] + 1
    assert not after["deleted"]
    assert after["payload"]["booking_status"] == "CANCELLED"
    assert after["payload"]["payment_status"] == payment_status
    assert after["payload"]["accepted_payment_id"] is None
    assert after["payload"]["seats"] and not any(
        seat["valid_ticket"] for seat in after["payload"]["seats"]
    )


@pytest.mark.parametrize("expires", [True, False], ids=["expiry-wins", "no-expiry"])
def test_cancellation_waits_for_expiry(ready, pending_order, monkeypatch, expires):
    booking_id, reservation_id = pending_order
    showtime_id = 1
    seat_query = select(SeatStatus).where(SeatStatus.showtime_id == showtime_id)
    with Session(ready) as db:
        deadline = db.get(Reservation, reservation_id).expires_at
        held_versions = {seat.seat_id: seat.version for seat in db.scalars(seat_query)}
    assert held_versions.keys() == {1, 2}

    expiry_time = deadline + timedelta(seconds=1 if expires else -1)
    monkeypatch.setattr(reservations, "now", lambda: expiry_time)

    def cancel(db):
        if not expires:
            return bookings.cancel(db, booking_id, "CANCELLED")
        with pytest.raises(HTTPException) as error:
            bookings.cancel(db, booking_id, "CANCELLED")
        db.rollback()
        return error.value

    expired_count, result = run_during_expiry(ready, showtime_id, cancel, locks_seats=not expires)
    expected_events = ["CheckoutCreated.v1"]
    if expires:
        assert expired_count == 1
        assert result.status_code == 409
        assert result.detail == "Chỉ có thể hủy đơn đang chờ xử lý"
        expected_booking = ("EXPIRED", "FAILED")
        expected_reservation = "EXPIRED"
        expected_events.append("BookingExpired.v1")
    else:
        assert expired_count == 0
        assert result["bookingId"] == booking_id
        expected_booking = ("CANCELLED", "CANCELLED")
        assert (result["bookingStatus"], result["paymentStatus"]) == expected_booking
        expected_reservation = "RELEASED"

    with Session(ready) as db:
        booking = db.get(Booking, booking_id)
        assert (booking.booking_status, booking.payment_status) == expected_booking
        assert db.get(Reservation, reservation_id).status == expected_reservation
        seats = list(db.scalars(seat_query))
        assert {seat.seat_id: seat.version for seat in seats} == {
            seat_id: version + 1 for seat_id, version in held_versions.items()
        }
        for seat in seats:
            assert seat.status == "AVAILABLE"
            assert seat.hold_by_user_id is None and seat.hold_expired_at is None
        tickets = list(db.scalars(select(Ticket).where(Ticket.booking_id == booking_id)))
        assert len(tickets) == 2 and all(t.status == "CANCELLED" and t.ticket_code is None and t.issued_at is None for t in tickets)
        booking_events = select(OutboxRecord.event_type).where(
            OutboxRecord.aggregate_id == f"booking:{booking_id}"
        )
        assert sorted(db.scalars(booking_events)) == sorted(expected_events)
