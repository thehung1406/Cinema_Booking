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
        assert db.scalar(select(Ticket.id)) is None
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


def test_expired_order_cannot_be_cancelled(ready, pending_order, monkeypatch):
    booking_id, reservation_id = pending_order
    with Session(ready) as db:
        deadline = db.get(Reservation, reservation_id).expires_at
        monkeypatch.setattr(reservations, "now", lambda: deadline + timedelta(seconds=1))
        assert reservations.expire_show(db, 1) == 1
        db.commit()

    with Session(ready) as db:
        with pytest.raises(HTTPException) as error:
            bookings.cancel(db, booking_id, "CANCELLED")
        assert error.value.status_code == 409
        booking = db.get(Booking, booking_id)
        assert (booking.booking_status, booking.payment_status) == ("EXPIRED", "FAILED")
        assert db.get(Reservation, reservation_id).status == "EXPIRED"
