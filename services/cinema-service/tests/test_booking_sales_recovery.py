import json
import os
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from booking_service.config import Settings as BookingSettings
from booking_service.main import create_app as booking_app
from booking_service.models import SalesConfiguration
from cinema_service.config import Settings as CinemaSettings
from cinema_service.main import create_app as cinema_app
from cinema_service.models import SeatType, Showtime


@pytest.fixture
def booking_recovery_store(monkeypatch):
    url = os.environ.get("BOOKING_DATABASE_URL", "")
    redis_url = os.environ.get("BOOKING_REDIS_URL", "")
    if "test" not in url or "test" not in redis_url:
        pytest.skip("Isolated Booking PostgreSQL and Redis are required")

    schema = f"booking_recovery_{uuid4().hex}"
    root = create_engine(url)
    with root.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    scoped_url = make_url(url).update_query_dict({"options": f"-csearch_path={schema},public"})
    engine = create_engine(scoped_url)
    monkeypatch.setenv("BOOKING_DATABASE_URL", scoped_url.render_as_string(hide_password=False))
    # Keep the test's hold keys away from the Booking suite's Redis flushes.
    redis_url = urlunsplit(urlsplit(redis_url)._replace(path="/15"))
    config = Config(str(Path(__file__).resolve().parents[2] / "booking-service" / "alembic.ini"))
    try:
        command.upgrade(config, "head")
        yield engine, redis_url
    finally:
        engine.dispose()
        with root.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        root.dispose()


@pytest.mark.parametrize(("network_failure", "retry_action"), [("before_import", "open"), ("lost_ack", "publish")])
def test_price_recovery_never_allows_old_price_holds(cinema_store, booking_recovery_store, network_failure, retry_action):
    booking_store, redis_url = booking_recovery_store
    show_id = uuid4().int % 2_000_000_000 + 1
    with cinema_store.begin() as connection:
        connection.execute(text("""
            INSERT INTO theaters (id, name, address, city) VALUES (1, 'Cinema', 'Address', 'City');
            INSERT INTO cinema_rooms (id, theater_id, name, capacity, room_type_id, status)
            SELECT 1, 1, 'Room 1', 10, id, 'ACTIVE' FROM room_types WHERE code = '2D';
            INSERT INTO seat_types (id, room_id, name, base_price) VALUES (1, 1, 'Standard', 75000);
            INSERT INTO seats (id, room_id, seat_type_id, seat_name, status) VALUES (1, 1, 1, 'A1', 'ACTIVE');
            INSERT INTO showtimes (id, film_id, room_id, format_id, show_date, start_time, end_time, catalog_film_snapshot)
            VALUES (:show_id, 1, 1, 1, CURRENT_DATE + 5, '18:00', '20:00',
                    '{"id": 1, "title": "Film", "catalog_version": 1, "format_ids": [1], "format_name": "2D"}');
        """), {"show_id": show_id})

    service_key = "isolated-cinema-recovery-test-key-32-characters"
    booking_settings = BookingSettings(
        writes_enabled=True,
        redis_url=redis_url,
        caller_key_hashes={"cinema": sha256(service_key.encode()).hexdigest()},
    )
    identity = httpx.MockTransport(lambda request: httpx.Response(200, json={
        "user_id": 1, "role": "ADMIN", "is_active": True,
        "permissions": ["showtimes.manage", "seat_types.manage"],
    }))
    headers = {"Authorization": "Bearer isolated-token"}
    sales_action = f"/admin/showtimes/{show_id}/sales"
    seat_availability = f"/seats/showtime/{show_id}"
    seat_selection = {"showtime_id": show_id, "seat_ids": [1]}

    with TestClient(booking_app(booking_settings, engine=booking_store, auth_transport=identity)) as booking:
        interrupt = False
        imports = []

        def booking_http(request):
            importing = request.url.path.endswith("/import")
            if importing:
                body = json.loads(request.content)
                imports.append((body["snapshot"], body["digest"]))
                if interrupt and network_failure == "before_import":
                    raise httpx.ConnectTimeout("Booking import timed out", request=request)
            response = booking.request(
                request.method, request.url.raw_path.decode(), headers=request.headers, content=request.content,
            )
            if importing and interrupt:
                assert response.status_code == 200, response.text
                raise httpx.ReadTimeout("Booking import acknowledgement was lost", request=request)
            return response

        app = cinema_app(
            CinemaSettings(writes_enabled=True, service_key=service_key),
            engine=cinema_store, auth_transport=identity, read_transport=httpx.MockTransport(booking_http),
        )
        with TestClient(app) as cinema:
            published = cinema.post(f"{sales_action}/publish", headers=headers)
            assert published.status_code == 200, published.text
            assert published.json()["sales_version"] == 1
            old_seat = booking.get(seat_availability).json()[0]
            assert (old_seat["price"], old_seat["status"]) == (75000, "AVAILABLE")

            interrupt = True
            changed = cinema.put("/admin/prices/1", headers=headers, json={
                "room_id": 1, "name": "Standard", "base_price": "90000.00",
            })
            assert changed.status_code == 503, changed.text
            with Session(cinema_store) as db:
                show = db.get(Showtime, show_id)
                assert db.get(SeatType, 1).base_price == 90000
                assert (show.sales_version, show.sales_acknowledged, show.sales_state) == (2, False, "CLOSED")
            hold = booking.post("/seats/hold", headers=headers, json=seat_selection)
            assert hold.status_code == 409, hold.text
            assert booking.get(seat_availability).json()[0]["status"] == "UNAVAILABLE"
            with Session(booking_store) as db:
                gate = db.scalar(select(SalesConfiguration).where(SalesConfiguration.is_current.is_(True)))
                assert gate.sales_version == (1 if network_failure == "before_import" else 2)
                assert gate.is_open is False

            interrupt = False
            retried = cinema.post(f"{sales_action}/{retry_action}", headers=headers)
            assert retried.status_code == 200, retried.text
            assert retried.json()["sales_version"] == 2
            assert imports[1] == imports[2]
            with Session(cinema_store) as db:
                show = db.get(Showtime, show_id)
                assert (show.sales_version, show.sales_acknowledged, show.sales_state) == (2, True, "OPEN")
            with Session(booking_store) as db:
                old_config = db.get(SalesConfiguration, (show_id, 1))
                new_config = db.get(SalesConfiguration, (show_id, 2))
                assert (old_config.snapshot, old_config.digest) == imports[0]
                assert (new_config.snapshot, new_config.digest) == imports[1]
                assert old_config.is_current is False and new_config.is_current is True
                assert new_config.is_open is True

            hold = booking.post("/seats/hold", headers=headers, json=seat_selection)
            assert hold.status_code == 200, hold.text
            try:
                new_seat = booking.get(seat_availability, headers=headers).json()[0]
                assert (new_seat["price"], new_seat["status"], new_seat["is_held_by_me"]) == (90000, "HOLD", True)
            finally:
                released = booking.post("/seats/release", headers=headers, json=seat_selection)
                assert released.status_code == 200, released.text
