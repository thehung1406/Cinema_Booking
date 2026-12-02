"""End-to-end synchronous /admin/reports and /admin/reports.csv across real owner APIs and Gateway."""

from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[2]
for owner in ["booking", "cinema", "catalog", "review", "identity"]:
    tests_dir = str(ROOT / f"services/{owner}-service/tests")
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)

from booking_support import booking_store  # noqa: F401
from catalog_support import catalog_store, catalog_settings  # noqa: F401
from cinema_support import cinema_store  # noqa: F401
from identity_support import (  # noqa: F401
    identity_cache,
    identity_client,
    identity_schema,
    identity_settings,
    identity_store,
    login,
)
from review_support import review_store, review_settings  # noqa: F401

from booking_service.config import Settings as BookingSettings
from booking_service.main import create_app as booking_app
from booking_service.models import Booking, SeatStatus, Ticket
from catalog_service.main import create_app as catalog_app
from catalog_service.models import Film, Format, Genre
from cinema_service.config import Settings as CinemaSettings
from cinema_service.main import create_app as cinema_app
from cinema_service.models import CinemaRoom, RoomType, Seat, SeatType, Showtime, Theater
from gateway.app.config import GatewaySettings
from gateway.app.main import create_app as gateway_app
from identity_service.models import Permission, RolePermission, User
from identity_service.tokens import passwords
from review_service.main import create_app as review_app
from review_service.models import Review, ReviewSentiment


@pytest.mark.parametrize("current_film", [101, 202])
def test_synchronous_gateway_reports_across_real_owner_services(
    identity_store,
    identity_client,
    booking_store,
    cinema_store,
    catalog_store,
    catalog_settings,
    review_store,
    review_settings,
    current_film,
):
    now = datetime.now(timezone.utc)
    show_day = now.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).date()

    # Identity: grant reports.view to ADMIN only, create a STAFF user without reports.view.
    with Session(identity_store) as db:
        perm = Permission(id=7, code="reports.view", name="reports.view")
        db.add(perm)
        db.flush()
        db.add(RolePermission(role_id=2, permission_id=perm.id))
        db.add(
            User(
                username="staff-no-report",
                email="staff@example.com",
                full_name="Staff",
                role_id=3,
                password=passwords.hash("Strong-test-password"),
            )
        )
        db.commit()

    # Catalog: film 101 is retired (formula-like title to verify CSV escaping), film 202 is active.
    with Session(catalog_store) as db:
        genre = Genre(id=1, name="Drama")
        fmt = Format(id=1, code="2D", name="2D")
        db.add_all([genre, fmt])
        db.flush()
        db.add_all([
            Film(
                id=101,
                title="=Hành trình cũ",
                duration_minutes=120,
                release_date=show_day - timedelta(days=10),
                end_date=show_day + timedelta(days=10),
                genre_items=[genre],
                format_items=[fmt],
                deleted_at=now,
            ),
            Film(
                id=202,
                title="Phim Rạp 302",
                duration_minutes=110,
                release_date=show_day - timedelta(days=5),
                end_date=show_day + timedelta(days=15),
                genre_items=[genre],
                format_items=[fmt],
            ),
        ])
        db.commit()

    # Cinema: Theater 301 has showtime 10 (film = current_film, 2 active seats); Theater 302 has film 202.
    with Session(cinema_store) as db:
        rt_id = db.scalar(select(RoomType.id).where(RoomType.code == "2D"))
        db.add_all([
            Theater(id=301, name="Theater 301", address="Addr 1", city="HN"),
            Theater(id=302, name="Theater 302", address="Addr 2", city="HN"),
        ])
        db.flush()
        db.add_all([
            CinemaRoom(id=10, theater_id=301, name="R1", capacity=10, room_type_id=rt_id, status="ACTIVE"),
            CinemaRoom(id=20, theater_id=302, name="R2", capacity=10, room_type_id=rt_id, status="ACTIVE"),
        ])
        db.flush()
        db.add_all([
            SeatType(id=1, room_id=10, name="Standard", base_price=Decimal("75000.00")),
            SeatType(id=2, room_id=20, name="Standard", base_price=Decimal("75000.00")),
        ])
        db.flush()
        db.add_all([
            Seat(id=1, room_id=10, seat_type_id=1, seat_name="A1", status="ACTIVE"),
            Seat(id=2, room_id=10, seat_type_id=1, seat_name="A2", status="ACTIVE"),
            Seat(id=3, room_id=20, seat_type_id=2, seat_name="B1", status="ACTIVE"),
        ])
        db.flush()
        db.add_all([
            Showtime(
                id=10,
                film_id=current_film,
                room_id=10,
                format_id=1,
                show_date=show_day,
                start_time=time(18, 0),
                end_time=time(20, 0),
                status="ACTIVE",
                sales_state="OPEN",
            ),
            Showtime(
                id=20,
                film_id=202,
                room_id=20,
                format_id=1,
                show_date=show_day,
                start_time=time(20, 0),
                end_time=time(22, 0),
                status="ACTIVE",
                sales_state="CLOSED",
            ),
        ])
        db.commit()

    # Booking: paid+confirmed booking for showtime 10 under historical film_id=101, theater_id=301.
    with booking_store.begin() as conn:
        for tbl in ("bookings", "tickets", "seat_status"):
            conn.execute(text(f"ALTER TABLE {tbl} DISABLE TRIGGER USER"))
    try:
        with Session(booking_store) as db:
            b = Booking(
                id=1,
                user_id=1,
                catalog_film_snapshot={"title": "Historical Snapshot"},
                film_id=101,
                theater_id=301,
                theater_name="Theater 301",
                room_name="R1",
                show_date=show_day,
                start_time=time(18, 0),
                checkout_digest="a" * 64,
                accepted_payment_id=1,
                showtime_id=10,
                booking_date=now,
                total_amount=Decimal("185000.00"),
                payment_method="VNPAY",
                payment_status="PAID",
                booking_status="CONFIRMED",
                created_at=now,
                expires_at=now + timedelta(minutes=10),
                currency="VND",
            )
            db.add(b)
            db.flush()
            db.add(SeatStatus(seat_id=1, showtime_id=10, status="BOOKED"))
            db.add(
                Ticket(
                    booking_id=1,
                    seat_id=1,
                    seat_name="A1",
                    seat_type="Standard",
                    price=Decimal("75000.00"),
                    ticket_code="TK-1-1",
                    status="ISSUED",
                    issued_at=now,
                )
            )
            db.commit()
    finally:
        with booking_store.begin() as conn:
            for tbl in ("bookings", "tickets", "seat_status"):
                conn.execute(text(f"ALTER TABLE {tbl} ENABLE TRIGGER USER"))

    # Review: 1 positive approved review for film 101, 1 negative approved review for film 202.
    with Session(review_store) as db:
        r1 = Review(user_id=1, film_id=101, content="Phim rất hay", content_version=1, moderation_status="approved", is_deleted=False, created_at=now, updated_at=now)
        r2 = Review(user_id=2, film_id=202, content="Không ấn tượng", content_version=1, moderation_status="approved", is_deleted=False, created_at=now, updated_at=now)
        db.add_all([r1, r2])
        db.flush()
        db.add_all([
            ReviewSentiment(review_id=r1.id, content_version=1, status="succeeded", label="positive", updated_at=now),
            ReviewSentiment(review_id=r2.id, content_version=1, status="succeeded", label="negative", updated_at=now),
        ])
        db.commit()

    b_client = TestClient(booking_app(BookingSettings(writes_enabled=True), engine=booking_store))
    cn_client = TestClient(cinema_app(CinemaSettings(writes_enabled=True), engine=cinema_store))
    ct_client = TestClient(catalog_app(catalog_settings, engine=catalog_store))
    rv_client = TestClient(review_app(review_settings, engine=review_store))

    clients = {
        "identity.test": identity_client,
        "booking.test": b_client,
        "cinema.test": cn_client,
        "catalog.test": ct_client,
        "review.test": rv_client,
    }

    class Owners(httpx.AsyncBaseTransport):
        async def handle_async_request(self, req):
            client = clients[req.url.host]
            response = client.request(
                req.method,
                req.url.raw_path.decode(),
                headers=dict(req.headers),
                content=await req.aread(),
            )
            return httpx.Response(
                response.status_code,
                headers=response.headers,
                stream=httpx.ByteStream(response.content),
                request=req,
            )

    domains = ("identity", "booking", "cinema", "catalog", "review")
    gw_cfg = GatewaySettings(
        _env_file=None,
        legacy_enabled=False,
        service_key=os.environ["GATEWAY_SERVICE_KEY"],
        upstreams={name: f"http://{name}.test" for name in domains},
        enabled_domains=list(domains),
        required_domains=["identity", "booking"],
    )

    with b_client, cn_client, ct_client, rv_client, TestClient(gateway_app(gw_cfg, transport=Owners())) as gw:
        admin_auth = {"Authorization": "Bearer " + login(identity_client, "admin")["access_token"]}
        staff_auth = {"Authorization": "Bearer " + login(identity_client, "staff-no-report")["access_token"]}
        query = {"start_date": show_day.isoformat(), "end_date": show_day.isoformat()}

        assert gw.get("/api/admin/reports", params=query).status_code == 401
        assert gw.get("/api/admin/reports", params=query, headers=staff_auth).status_code == 403

        film_report = gw.get("/api/admin/reports", params={**query, "film_id": 101}, headers=admin_auth)
        assert film_report.status_code == 200, film_report.text
        data = film_report.json()
        assert Decimal(data["revenue"]) == Decimal("185000")
        assert data["booking_count"] == 1 and data["ticket_count"] == 1
        assert data["seat_slots"] == (2 if current_film == 101 else 0)
        assert data["occupied_seats"] == (1 if current_film == 101 else 0)
        assert data["stale"] is False
        assert data["by_film"][0]["title"] == "=Hành trình cũ"
        assert data["sentiments"] == {"positive": 1, "neutral": 0, "negative": 0, "total": 1, "pending": 0, "coverage": 100.0}

        theater_report = gw.get("/api/admin/reports", params={**query, "theater_id": 302}, headers=admin_auth)
        assert theater_report.status_code == 200
        assert theater_report.json()["sentiments"] == {"positive": 0, "neutral": 0, "negative": 1, "total": 1, "pending": 0, "coverage": 100.0}

        csv_res = gw.get("/api/admin/reports.csv", params={**query, "film_id": 101}, headers=admin_auth)
        assert csv_res.status_code == 200
        assert csv_res.text.startswith("\ufefffilm_id,title,revenue_vnd,bookings,tickets,as_of,stale\r\n")
        assert "101,'=Hành trình cũ,185000.00,1,1," in csv_res.text
