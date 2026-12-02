import json

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway.app.config import GatewaySettings
from gateway.app.main import create_app

GATEWAY_KEY = "isolated-gateway-service-key-32-characters-test-only"
UPSTREAMS = {
    "identity": "http://identity:8084",
    "booking": "http://booking:8087",
    "cinema": "http://cinema:8086",
    "catalog": "http://catalog:8085",
    "review": "http://review:8083",
}


def _settings(**overrides):
    defaults = dict(
        _env_file=None,
        legacy_enabled=False,
        service_key=GATEWAY_KEY,
        upstreams=UPSTREAMS,
        enabled_domains=list(UPSTREAMS),
    )
    defaults.update(overrides)
    return GatewaySettings(**defaults)


def test_reports_auth_and_filter_validation():
    calls = []
    auth_reply = {"status": 200, "json": {"user_id": 1, "role": "ADMIN", "is_active": True, "permissions": ["reports.view"]}}

    async def transport(request: httpx.Request):
        calls.append((request.url.host, request.url.path, request.headers.get("x-service-key")))
        if request.url.host == "identity":
            return httpx.Response(auth_reply["status"], json=auth_reply["json"])
        raise AssertionError(f"Unexpected upstream call: {request.url}")

    with TestClient(create_app(_settings(), transport=httpx.MockTransport(transport))) as client:
        assert client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02").status_code == 401
        auth = {"Authorization": "Bearer valid-token"}

        auth_reply["json"] = {"user_id": 1, "role": "USER", "is_active": True, "permissions": []}
        assert client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02", headers=auth).status_code == 403

        auth_reply["json"] = {"user_id": 1, "role": "ADMIN", "is_active": False, "permissions": ["reports.view"]}
        assert client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02", headers=auth).status_code == 403

        auth_reply["status"] = 401
        assert client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02", headers=auth).status_code == 401

        auth_reply["status"] = 503
        assert client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02", headers=auth).status_code == 503

        auth_reply["status"] = 200
        auth_reply["json"] = {"user_id": 1, "role": "ADMIN", "is_active": True, "permissions": ["reports.view"]}
        assert client.get("/api/admin/reports", headers=auth).status_code == 422
        assert client.get("/api/admin/reports?start_date=2026-11-05&end_date=2026-11-01", headers=auth).status_code == 422
        assert client.get("/api/admin/reports?start_date=2026-01-01&end_date=2027-01-03", headers=auth).status_code == 422
        assert client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02&film_id=0", headers=auth).status_code == 422

    assert all(host == "identity" and key == GATEWAY_KEY for host, _, key in calls)

    with TestClient(create_app(_settings(service_key="short"), transport=httpx.MockTransport(transport))) as client:
        assert client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02", headers={"Authorization": "Bearer t"}).status_code == 503


def test_reports_aggregation_happy_path_and_csv_formula_escaping():
    seen = []

    async def transport(request: httpx.Request):
        body = json.loads(request.content.decode()) if request.content else None
        seen.append((request.url.host, request.url.path, body))
        if request.url.host == "identity":
            return httpx.Response(200, json={"user_id": 1, "role": "ADMIN", "is_active": True, "permissions": ["reports.view"]})
        if request.url.host == "booking":
            return httpx.Response(200, json={
                "by_film": [
                    {"film_id": 20, "revenue": "100000.00", "bookings": 1, "tickets": 1, "fallback_title": "Old 20"},
                    {"film_id": 10, "revenue": "250000.00", "bookings": 2, "tickets": 3, "fallback_title": "Old 10"},
                ],
                "occupied_seats_by_showtime": {"1": [1, 2, 99], "2": [5]},
            })
        if request.url.host == "cinema":
            return httpx.Response(200, json={
                "seat_slots": 5,
                "film_ids": [10, 20],
                "room_active_seats": {"7": [1, 2, 3], "8": [4, 5]},
                "showtimes": [
                    {"showtime_id": 1, "room_id": 7, "film_id": 10, "theater_id": 1},
                    {"showtime_id": 2, "room_id": 8, "film_id": 20, "theater_id": 1},
                ],
            })
        if request.url.host == "review":
            assert body["film_ids"] is None
            return httpx.Response(200, json={"positive": 4, "neutral": 1, "negative": 0, "total": 6, "pending": 1, "coverage": 83.33})
        if request.url.host == "catalog":
            assert body["include_retired"] is True
            return httpx.Response(200, json=[
                {"id": 10, "title": "=CMD('calc')"},
                {"id": 20, "title": "Phim Hai Mươi"},
            ])
        raise AssertionError(f"Unexpected host: {request.url.host}")

    auth = {"Authorization": "Bearer token"}
    with TestClient(create_app(_settings(), transport=httpx.MockTransport(transport))) as client:
        res = client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02", headers=auth)
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["revenue"] == "350000.00"
        assert data["booking_count"] == 3
        assert data["ticket_count"] == 4
        assert data["seat_slots"] == 5
        assert data["occupied_seats"] == 3
        assert data["occupancy"] == 60.0
        assert data["stale"] is False
        assert "watermarks" not in data
        assert [f["film_id"] for f in data["by_film"]] == [10, 20]
        assert data["by_film"][0]["title"] == "=CMD('calc')"
        assert data["sentiments"] == {"positive": 4, "neutral": 1, "negative": 0, "total": 6, "pending": 1, "coverage": 83.33}

        csv_res = client.get("/api/admin/reports.csv?start_date=2026-11-01&end_date=2026-11-02", headers=auth)
        assert csv_res.status_code == 200
        assert csv_res.headers["content-disposition"] == 'attachment; filename="cinema-report.csv"'
        assert csv_res.text.startswith("\ufefffilm_id,title,revenue_vnd,bookings,tickets,as_of,stale\r\n")
        assert "10,'=CMD('calc'),250000.00,2,3," in csv_res.text


def test_reports_theater_filter_short_circuits_empty_reviews_and_passes_film_ids():
    review_calls = []

    async def transport(request: httpx.Request):
        body = json.loads(request.content.decode()) if request.content else None
        if request.url.host == "identity":
            return httpx.Response(200, json={"user_id": 1, "role": "ADMIN", "is_active": True, "permissions": ["reports.view"]})
        if request.url.host == "booking":
            return httpx.Response(200, json={"by_film": [], "occupied_seats_by_showtime": {}})
        if request.url.host == "cinema":
            theater = request.url.params.get("theater_id")
            if theater == "99":
                return httpx.Response(200, json={"seat_slots": 0, "film_ids": [], "room_active_seats": {}, "showtimes": []})
            return httpx.Response(200, json={"seat_slots": 2, "film_ids": [101, 202], "room_active_seats": {"1": [1, 2]}, "showtimes": [{"showtime_id": 1, "room_id": 1, "film_id": 101, "theater_id": 5}]})
        if request.url.host == "review":
            review_calls.append(body)
            return httpx.Response(200, json={"positive": 1, "neutral": 0, "negative": 0, "total": 1, "pending": 0, "coverage": 100})
        raise AssertionError(f"Unexpected host: {request.url.host}")

    auth = {"Authorization": "Bearer token"}
    with TestClient(create_app(_settings(), transport=httpx.MockTransport(transport))) as client:
        empty_res = client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02&theater_id=99", headers=auth)
        assert empty_res.status_code == 200
        assert empty_res.json()["sentiments"] == {"positive": 0, "neutral": 0, "negative": 0, "total": 0, "pending": 0, "coverage": 0}
        assert review_calls == []

        scoped_res = client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02&theater_id=5", headers=auth)
        assert scoped_res.status_code == 200
        assert review_calls == [{"start_date": "2026-11-01", "end_date": "2026-11-02", "film_ids": [101, 202]}]


def test_reports_catalog_chunking_and_stale_fallback_and_core_503():
    catalog_batches = []
    fail_host = {"name": None}

    async def transport(request: httpx.Request):
        if request.url.host == fail_host["name"]:
            return httpx.Response(503, json={"detail": "down"})
        if request.url.host == "identity":
            return httpx.Response(200, json={"user_id": 1, "role": "ADMIN", "is_active": True, "permissions": ["reports.view"]})
        if request.url.host == "booking":
            return httpx.Response(200, json={
                "by_film": [
                    {"film_id": i, "revenue": "1000.00", "bookings": 1, "tickets": 1, "fallback_title": f"Fallback {i}" if i == 1 else None}
                    for i in range(1, 206)
                ],
                "occupied_seats_by_showtime": {},
            })
        if request.url.host == "cinema":
            return httpx.Response(200, json={"seat_slots": 0, "film_ids": [], "room_active_seats": {}, "showtimes": []})
        if request.url.host == "review":
            return httpx.Response(200, json={"positive": 0, "neutral": 0, "negative": 0, "total": 0, "pending": 0, "coverage": 0})
        if request.url.host == "catalog":
            body = json.loads(request.content.decode())
            catalog_batches.append(len(body["ids"]))
            return httpx.Response(200, json=[{"id": fid, "title": f"Film {fid}"} for fid in body["ids"] if fid != 2])
        raise AssertionError(f"Unexpected host: {request.url.host}")

    auth = {"Authorization": "Bearer token"}
    with TestClient(create_app(_settings(), transport=httpx.MockTransport(transport))) as client:
        res = client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02", headers=auth)
        assert res.status_code == 200
        assert catalog_batches == [200, 5]
        data = res.json()
        assert data["stale"] is True
        assert data["by_film"][1]["title"] == "Phim #2"

        fail_host["name"] = "catalog"
        cat_down = client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02", headers=auth)
        assert cat_down.status_code == 200
        assert cat_down.json()["stale"] is True
        assert cat_down.json()["by_film"][0]["title"] == "Fallback 1"

        for critical in ("booking", "cinema", "review"):
            fail_host["name"] = critical
            assert client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02", headers=auth).status_code == 503


def test_reports_theater_filter_batches_review_film_ids_over_10000():
    review_batches = []
    fail_second_batch = {"enabled": False}

    async def transport(request: httpx.Request):
        if request.url.host == "identity":
            return httpx.Response(200, json={"user_id": 1, "role": "ADMIN", "is_active": True, "permissions": ["reports.view"]})
        if request.url.host == "booking":
            return httpx.Response(200, json={"by_film": [], "occupied_seats_by_showtime": {}})
        if request.url.host == "cinema":
            return httpx.Response(200, json={
                "seat_slots": 0,
                "film_ids": list(range(1, 10_002)) + [1],
                "room_active_seats": {},
                "showtimes": [],
            })
        if request.url.host == "review":
            body = json.loads(request.content.decode())
            if len(body["film_ids"]) > 10_000:
                return httpx.Response(422, json={"detail": "too many film_ids"})
            review_batches.append(len(body["film_ids"]))
            if len(body["film_ids"]) == 10_000:
                return httpx.Response(200, json={"positive": 2, "neutral": 1, "negative": 0, "total": 4, "pending": 1, "coverage": 75.0})
            if fail_second_batch["enabled"]:
                return httpx.Response(503, json={"detail": "down"})
            return httpx.Response(200, json={"positive": 1, "neutral": 0, "negative": 1, "total": 2, "pending": 0, "coverage": 100.0})
        raise AssertionError(f"Unexpected host: {request.url.host}")

    auth = {"Authorization": "Bearer token"}
    with TestClient(create_app(_settings(), transport=httpx.MockTransport(transport))) as client:
        res = client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02&theater_id=5", headers=auth)
        assert res.status_code == 200, res.text
        assert review_batches == [10_000, 1]
        assert res.json()["sentiments"] == {
            "positive": 3,
            "neutral": 1,
            "negative": 1,
            "total": 6,
            "pending": 1,
            "coverage": 83.33,
        }

        review_batches.clear()
        csv_res = client.get("/api/admin/reports.csv?start_date=2026-11-01&end_date=2026-11-02&theater_id=5", headers=auth)
        assert csv_res.status_code == 200
        assert review_batches == [10_000, 1]

        fail_second_batch["enabled"] = True
        failed = client.get("/api/admin/reports?start_date=2026-11-01&end_date=2026-11-02&theater_id=5", headers=auth)
        assert failed.status_code == 503
