from datetime import date, datetime, time, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from cinema_platform.auth import hash_service_key
from cinema_service.config import Settings
from cinema_service.main import create_app
from cinema_service.models import CinemaRoom, RoomType, Seat, SeatType, Showtime, Theater

GATEWAY_KEY = "isolated-gateway-service-key-32-characters-test-only"
AI_KEY = "isolated-ai-service-key-32-characters-test-only"


def _seed(engine):
    now = datetime.now(timezone.utc)
    with Session(engine) as db:
        rt_id = db.scalar(select(RoomType.id).where(RoomType.code == "2D"))
        t1 = Theater(name="Theater 1", address="Addr 1", city="HN")
        t2 = Theater(name="Theater 2", address="Addr 2", city="HN")
        t_del = Theater(name="Deleted Theater", address="Addr 3", city="HN", deleted_at=now)
        db.add_all([t1, t2, t_del])
        db.flush()

        r1 = CinemaRoom(theater_id=t1.id, name="R1", capacity=10, room_type_id=rt_id, status="ACTIVE")
        r2 = CinemaRoom(theater_id=t2.id, name="R2", capacity=10, room_type_id=rt_id, status="ACTIVE")
        r_inactive = CinemaRoom(theater_id=t1.id, name="R3", capacity=10, room_type_id=rt_id, status="INACTIVE")
        r_del_theater = CinemaRoom(theater_id=t_del.id, name="R4", capacity=10, room_type_id=rt_id, status="ACTIVE")
        db.add_all([r1, r2, r_inactive, r_del_theater])
        db.flush()

        st1 = SeatType(room_id=r1.id, name="Std", base_price=75000)
        st2 = SeatType(room_id=r2.id, name="Std", base_price=75000)
        st3 = SeatType(room_id=r_inactive.id, name="Std", base_price=75000)
        st4 = SeatType(room_id=r_del_theater.id, name="Std", base_price=75000)
        db.add_all([st1, st2, st3, st4])
        db.flush()

        s1 = Seat(room_id=r1.id, seat_type_id=st1.id, seat_name="A1", status="ACTIVE")
        s2 = Seat(room_id=r1.id, seat_type_id=st1.id, seat_name="A2", status="ACTIVE")
        s_inactive = Seat(room_id=r1.id, seat_type_id=st1.id, seat_name="A3", status="MAINTENANCE")
        s_deleted = Seat(room_id=r1.id, seat_type_id=st1.id, seat_name="A4", status="ACTIVE", deleted_at=now)
        s_r2 = Seat(room_id=r2.id, seat_type_id=st2.id, seat_name="B1", status="ACTIVE")
        s_r3 = Seat(room_id=r_inactive.id, seat_type_id=st3.id, seat_name="C1", status="ACTIVE")
        s_r4 = Seat(room_id=r_del_theater.id, seat_type_id=st4.id, seat_name="D1", status="ACTIVE")
        db.add_all([s1, s2, s_inactive, s_deleted, s_r2, s_r3, s_r4])
        db.flush()

        # Included: past COMPLETED/CLOSED showtime and OPEN active showtime in same room r1.
        sh1 = Showtime(
            film_id=101, room_id=r1.id, format_id=1, show_date=date(2026, 11, 1),
            start_time=time(10, 0), end_time=time(12, 0), status="COMPLETED", sales_state="CLOSED",
        )
        sh2 = Showtime(
            film_id=101, room_id=r1.id, format_id=1, show_date=date(2026, 11, 2),
            start_time=time(14, 0), end_time=time(16, 0), status="ACTIVE", sales_state="OPEN",
        )
        sh3 = Showtime(
            film_id=202, room_id=r2.id, format_id=1, show_date=date(2026, 11, 2),
            start_time=time(18, 0), end_time=time(20, 0), status="ACTIVE", sales_state="CLOSED",
        )
        # Excluded: CANCELLED, deleted_at, inactive room, deleted theater, out-of-range.
        sh_cancelled = Showtime(
            film_id=101, room_id=r1.id, format_id=1, show_date=date(2026, 11, 2),
            start_time=time(21, 0), end_time=time(23, 0), status="CANCELLED", sales_state="CLOSED",
        )
        sh_deleted = Showtime(
            film_id=101, room_id=r1.id, format_id=1, show_date=date(2026, 11, 3),
            start_time=time(10, 0), end_time=time(12, 0), status="ACTIVE", sales_state="CLOSED", deleted_at=now,
        )
        sh_inactive_room = Showtime(
            film_id=101, room_id=r_inactive.id, format_id=1, show_date=date(2026, 11, 2),
            start_time=time(10, 0), end_time=time(12, 0), status="ACTIVE", sales_state="OPEN",
        )
        sh_del_theater = Showtime(
            film_id=101, room_id=r_del_theater.id, format_id=1, show_date=date(2026, 11, 2),
            start_time=time(10, 0), end_time=time(12, 0), status="ACTIVE", sales_state="OPEN",
        )
        sh_out = Showtime(
            film_id=303, room_id=r1.id, format_id=1, show_date=date(2026, 11, 10),
            start_time=time(10, 0), end_time=time(12, 0), status="ACTIVE", sales_state="OPEN",
        )
        db.add_all([sh1, sh2, sh3, sh_cancelled, sh_deleted, sh_inactive_room, sh_del_theater, sh_out])
        db.commit()
        return {
            "t1": t1.id,
            "t2": t2.id,
            "r1": r1.id,
            "r2": r2.id,
            "r1_seats": [s1.id, s2.id],
            "r2_seats": [s_r2.id],
            "sh1": sh1.id,
            "sh2": sh2.id,
            "sh3": sh3.id,
        }


def test_cinema_reports_summary_auth_filters_and_capacity(cinema_store):
    ids = _seed(cinema_store)
    cfg = Settings(
        caller_key_hashes={
            "gateway": hash_service_key(GATEWAY_KEY),
            "ai": hash_service_key(AI_KEY),
        }
    )
    app = create_app(cfg, engine=cinema_store)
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
            "seat_slots": 5,
            "film_ids": [101, 202],
            "room_active_seats": {
                str(ids["r1"]): ids["r1_seats"],
                str(ids["r2"]): ids["r2_seats"],
            },
            "showtimes": [
                {"showtime_id": ids["sh1"], "room_id": ids["r1"], "film_id": 101, "theater_id": ids["t1"]},
                {"showtime_id": ids["sh2"], "room_id": ids["r1"], "film_id": 101, "theater_id": ids["t1"]},
                {"showtime_id": ids["sh3"], "room_id": ids["r2"], "film_id": 202, "theater_id": ids["t2"]},
            ],
        }

        filtered = client.get(
            "/internal/v1/reports/summary",
            params={**params, "theater_id": ids["t2"], "film_id": 202},
            headers=gw_headers,
        )
        assert filtered.status_code == 200
        assert filtered.json() == {
            "seat_slots": 1,
            "film_ids": [202],
            "room_active_seats": {str(ids["r2"]): ids["r2_seats"]},
            "showtimes": [
                {"showtime_id": ids["sh3"], "room_id": ids["r2"], "film_id": 202, "theater_id": ids["t2"]},
            ],
        }

        empty = client.get(
            "/internal/v1/reports/summary",
            params={**params, "theater_id": 99999},
            headers=gw_headers,
        )
        assert empty.status_code == 200
        assert empty.json() == {
            "seat_slots": 0,
            "film_ids": [],
            "room_active_seats": {},
            "showtimes": [],
        }
