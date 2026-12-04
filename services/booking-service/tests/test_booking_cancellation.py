from booking_support import hold_token, count_live_holds, showtime_holds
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
from booking_service.models import Booking, SeatStatus, Ticket
from booking_support import run_during_expiry
from cinema_platform.events import OutboxRecord
from test_booking import ready, request


@pytest.fixture
def pending_order(ready):
    with Session(ready) as db:
        reservations.hold(db, 1, [1, 2], 1)
        order = bookings.create(db, request(), 1, "staff-cancel")
        return order["bookingId"]


@pytest.mark.parametrize("payment_status", ["CANCELLED", "FAILED"])
def test_staff_cancellation_releases_holds_and_updates_reporting(
    ready, pending_order, payment_status
):
    booking_id = pending_order
    assert count_live_holds(ready, 1) == 2

    principal = dict(user_id=2, role="USER", is_active=True, permissions=[])
    from cinema_platform.auth import hash_service_key
    gw_key = "isolated-gateway-service-key-32-characters-test-only"
    app = create_app(
        Settings(
            service_key="isolated-internal-service-key-32-characters-test-only",
            caller_key_hashes={"gateway": hash_service_key(gw_key)},
            writes_enabled=True,
        ),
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
            assert count_live_holds(ready, 1) == 2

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
        show_date = booking.show_date
        assert (booking.booking_status, booking.payment_status) == ("CANCELLED", payment_status)
        assert count_live_holds(ready, 1) == 0
        assert all(s.status == "AVAILABLE" for s in db.scalars(select(SeatStatus)))
        tickets = list(db.scalars(select(Ticket).where(Ticket.booking_id == booking_id)))
        assert len(tickets) == 2 and all(t.status == "CANCELLED" and t.ticket_code is None for t in tickets)
        booking_events = select(OutboxRecord.event_type).where(
            OutboxRecord.aggregate_id == f"booking:{booking_id}"
        )
        assert list(db.scalars(booking_events)) == ["CheckoutCreated.v1"]

    with TestClient(app) as client:
        summary = client.get(
            "/internal/v1/reports/summary",
            params={"start_date": show_date.isoformat(), "end_date": show_date.isoformat()},
            headers={"X-Service-Key": gw_key},
        )
        assert summary.status_code == 200
        assert summary.json() == {"by_film": [], "occupied_seats_by_showtime": {}}


@pytest.mark.parametrize("expires", [True, False], ids=["expiry-wins", "no-expiry"])
def test_cancellation_waits_for_expiry(ready, pending_order, monkeypatch, expires):
    booking_id = pending_order
    showtime_id = 1
    with Session(ready) as db:
        deadline = db.get(Booking, booking_id).expires_at

    expiry_time = deadline + timedelta(seconds=1 if expires else -1)
    monkeypatch.setattr(reservations, "db_now", lambda db: expiry_time)

    def cancel(db):
        if not expires:
            return bookings.cancel(db, booking_id, "CANCELLED")
        with pytest.raises(HTTPException) as error:
            bookings.cancel(db, booking_id, "CANCELLED")
        db.rollback()
        return error.value

    expired_count, result = run_during_expiry(ready, showtime_id, cancel)
    expected_events = ["CheckoutCreated.v1"]
    if expires:
        assert expired_count == 1
        assert result.status_code == 409
        assert result.detail == "Chỉ có thể hủy đơn đang chờ xử lý"
        expected_booking = ("EXPIRED", "FAILED")
        expected_events.append("BookingExpired.v1")
    else:
        assert expired_count == 0
        assert result["bookingId"] == booking_id
        expected_booking = ("CANCELLED", "CANCELLED")
        assert (result["bookingStatus"], result["paymentStatus"]) == expected_booking

    with Session(ready) as db:
        booking = db.get(Booking, booking_id)
        assert (booking.booking_status, booking.payment_status) == expected_booking
        assert count_live_holds(ready, showtime_id) == 0
        assert all(s.status == "AVAILABLE" for s in db.scalars(select(SeatStatus)))
        tickets = list(db.scalars(select(Ticket).where(Ticket.booking_id == booking_id)))
        assert len(tickets) == 2 and all(t.status == "CANCELLED" and t.ticket_code is None for t in tickets)
        booking_events = select(OutboxRecord.event_type).where(
            OutboxRecord.aggregate_id == f"booking:{booking_id}"
        )
        assert sorted(db.scalars(booking_events)) == sorted(expected_events)
