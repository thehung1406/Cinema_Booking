from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlmodel import Session

from booking_service.config import Settings
from booking_service.main import create_app
from booking_service.models import Booking, SeatStatus, Ticket
from cinema_platform.auth import hash_service_key

GATEWAY_KEY = "isolated-gateway-service-key-32-characters-test-only"
AI_KEY = "isolated-ai-service-key-32-characters-test-only"


def _seed_booking(
    db: Session,
    *,
    user_id: int,
    showtime_id: int,
    film_id: int,
    theater_id: int,
    show_date: date,
    total_amount: Decimal,
    booking_status: str,
    payment_status: str,
    accepted_payment_id: int | None,
    film_title: str | None,
    seats: list[tuple[int, str, str]],
    currency: str = "VND",
) -> Booking:
    now = datetime.now(timezone.utc)
    snapshot = {"title": film_title} if film_title is not None else {}
    booking = Booking(
        user_id=user_id,
        catalog_film_snapshot=snapshot,
        film_id=film_id,
        theater_id=theater_id,
        theater_name=f"Theater {theater_id}",
        room_name="Room 1",
        show_date=show_date,
        start_time=time(18, 0),
        checkout_digest="a" * 64,
        accepted_payment_id=accepted_payment_id,
        showtime_id=showtime_id,
        booking_date=now,
        total_amount=total_amount,
        payment_method="VNPAY",
        payment_status=payment_status,
        booking_status=booking_status,
        created_at=now,
        expires_at=now + timedelta(minutes=10),
        currency=currency,
    )
    db.add(booking)
    db.flush()
    for seat_id, seat_status, ticket_status in seats:
        if seat_status == "BOOKED":
            db.add(
                SeatStatus(
                    seat_id=seat_id,
                    showtime_id=showtime_id,
                    status="BOOKED",
                )
            )
        issued_at = now if ticket_status in {"ISSUED", "USED"} else None
        ticket_code = f"TK-{booking.id}-{seat_id}" if issued_at else None
        db.add(
            Ticket(
                booking_id=booking.id,
                seat_id=seat_id,
                seat_name=f"A{seat_id}",
                seat_type="Standard",
                price=Decimal("75000.00"),
                ticket_code=ticket_code,
                status=ticket_status,
                issued_at=issued_at,
            )
        )
    return booking


def test_booking_reports_summary_auth_filters_and_aggregates(booking_store):
    with booking_store.begin() as conn:
        for tbl in ("bookings", "tickets", "seat_status"):
            conn.execute(text(f"ALTER TABLE {tbl} DISABLE TRIGGER USER"))

    try:
        with Session(booking_store) as db:
            # Multi-seat PAID+CONFIRMED booking including food (150k tickets + 50k food = 200k).
            # Revenue must be 200k once (not 400k when joining 2 tickets).
            _seed_booking(
                db,
                user_id=1,
                showtime_id=10,
                film_id=101,
                theater_id=301,
                show_date=date(2026, 11, 2),
                total_amount=Decimal("200000.00"),
                booking_status="CONFIRMED",
                payment_status="PAID",
                accepted_payment_id=1,
                film_title="  Old Film Title  ",
                seats=[(1, "BOOKED", "ISSUED"), (2, "BOOKED", "USED")],
            )
            # Newer booking for same film with blank title; fallback should keep "Old Film Title".
            _seed_booking(
                db,
                user_id=2,
                showtime_id=11,
                film_id=101,
                theater_id=302,
                show_date=date(2026, 11, 3),
                total_amount=Decimal("90000.00"),
                booking_status="CONFIRMED",
                payment_status="PAID",
                accepted_payment_id=2,
                film_title="   ",
                seats=[(3, "BOOKED", "ISSUED"), (4, "BOOKED", "CANCELLED")],
            )
            # Excluded: PENDING / CANCELLED / EXPIRED / out-of-range.
            _seed_booking(
                db,
                user_id=3,
                showtime_id=12,
                film_id=101,
                theater_id=301,
                show_date=date(2026, 11, 2),
                total_amount=Decimal("999000.00"),
                booking_status="PENDING",
                payment_status="PENDING",
                accepted_payment_id=None,
                film_title="Ignored Pending",
                seats=[(5, "AVAILABLE", "PENDING")],
            )
            _seed_booking(
                db,
                user_id=4,
                showtime_id=13,
                film_id=202,
                theater_id=301,
                show_date=date(2026, 11, 2),
                total_amount=Decimal("120000.00"),
                booking_status="CANCELLED",
                payment_status="CANCELLED",
                accepted_payment_id=None,
                film_title="Ignored Cancelled",
                seats=[(6, "AVAILABLE", "CANCELLED")],
            )
            _seed_booking(
                db,
                user_id=5,
                showtime_id=14,
                film_id=202,
                theater_id=301,
                show_date=date(2026, 11, 10),
                total_amount=Decimal("80000.00"),
                booking_status="CONFIRMED",
                payment_status="PAID",
                accepted_payment_id=3,
                film_title="Out Of Range",
                seats=[(7, "BOOKED", "ISSUED")],
            )
            db.commit()
    finally:
        with booking_store.begin() as conn:
            for tbl in ("bookings", "tickets", "seat_status"):
                conn.execute(text(f"ALTER TABLE {tbl} ENABLE TRIGGER USER"))

    cfg = Settings(
        caller_key_hashes={
            "gateway": hash_service_key(GATEWAY_KEY),
            "ai": hash_service_key(AI_KEY),
        }
    )
    app = create_app(cfg, engine=booking_store)
    gw_headers = {"X-Service-Key": GATEWAY_KEY}
    ai_headers = {"X-Service-Key": AI_KEY}
    params = {"start_date": "2026-11-01", "end_date": "2026-11-05"}

    with TestClient(app) as client:
        assert client.get("/internal/v1/reports/summary", params=params).status_code == 401
        assert client.get("/internal/v1/reports/summary", params=params, headers=ai_headers).status_code == 403
        assert client.get(
            "/internal/v1/reports/summary",
            params={"start_date": "2026-11-05", "end_date": "2026-11-01"},
            headers=gw_headers,
        ).status_code == 422
        assert client.get(
            "/internal/v1/reports/summary",
            params={"start_date": "2026-01-01", "end_date": "2027-01-03"},
            headers=gw_headers,
        ).status_code == 422

        all_res = client.get("/internal/v1/reports/summary", params=params, headers=gw_headers)
        assert all_res.status_code == 200, all_res.text
        assert all_res.json() == {
            "by_film": [
                {
                    "film_id": 101,
                    "revenue": "290000.00",
                    "bookings": 2,
                    "tickets": 3,
                    "fallback_title": "Old Film Title",
                }
            ],
            "occupied_seats_by_showtime": {"10": [1, 2], "11": [3]},
        }

        theater_res = client.get(
            "/internal/v1/reports/summary",
            params={**params, "theater_id": 301, "film_id": 101},
            headers=gw_headers,
        )
        assert theater_res.status_code == 200
        assert theater_res.json() == {
            "by_film": [
                {
                    "film_id": 101,
                    "revenue": "200000.00",
                    "bookings": 1,
                    "tickets": 2,
                    "fallback_title": "Old Film Title",
                }
            ],
            "occupied_seats_by_showtime": {"10": [1, 2]},
        }


def test_booking_reports_summary_uses_single_snapshot_across_queries(booking_store):
    cfg = Settings(caller_key_hashes={"gateway": hash_service_key(GATEWAY_KEY)})
    app = create_app(cfg, engine=booking_store)
    gw_headers = {"X-Service-Key": GATEWAY_KEY}
    params = {"start_date": "2026-11-01", "end_date": "2026-11-05"}
    injected = {"done": False}

    def commit_between_queries(conn, cursor, statement, parameters, context, executemany):
        if injected["done"] or "WITH eligible AS" not in statement:
            return
        injected["done"] = True
        with Session(booking_store) as concurrent_db:
            _seed_booking(
                concurrent_db,
                user_id=99,
                showtime_id=44,
                film_id=505,
                theater_id=301,
                show_date=date(2026, 11, 2),
                total_amount=Decimal("150000.00"),
                booking_status="CONFIRMED",
                payment_status="PAID",
                accepted_payment_id=99,
                film_title="Concurrent Snapshot Film",
                seats=[(8, "BOOKED", "ISSUED")],
            )
            concurrent_db.commit()

    with booking_store.begin() as conn:
        for tbl in ("bookings", "tickets", "seat_status"):
            conn.execute(text(f"ALTER TABLE {tbl} DISABLE TRIGGER USER"))
    event.listen(booking_store, "after_cursor_execute", commit_between_queries)
    try:
        with TestClient(app) as client:
            during = client.get("/internal/v1/reports/summary", params=params, headers=gw_headers)
            assert during.status_code == 200, during.text
            assert injected["done"] is True
            assert during.json() == {"by_film": [], "occupied_seats_by_showtime": {}}

            after = client.get("/internal/v1/reports/summary", params=params, headers=gw_headers)
            assert after.status_code == 200, after.text
            assert after.json() == {
                "by_film": [
                    {
                        "film_id": 505,
                        "revenue": "150000.00",
                        "bookings": 1,
                        "tickets": 1,
                        "fallback_title": "Concurrent Snapshot Film",
                    }
                ],
                "occupied_seats_by_showtime": {"44": [8]},
            }
    finally:
        event.remove(booking_store, "after_cursor_execute", commit_between_queries)
        with booking_store.begin() as conn:
            for tbl in ("bookings", "tickets", "seat_status"):
                conn.execute(text(f"ALTER TABLE {tbl} ENABLE TRIGGER USER"))
