from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier
import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from cinema_service.models import Theater,CinemaRoom,RoomType,SeatType,Seat,Showtime
from cinema_service import service
from cinema_service.clients import Clients,RemoteFailure
from cinema_service.config import Settings
from cinema_service.contracts import SalesSnapshot
from cinema_service.main import create_app


def seed(engine):
    with Session(engine) as db:
        db.add(Theater(id=1,name="Test cinema",address="Test",city="Test")); db.flush()
        room_type_id = db.scalar(select(RoomType.id).where(RoomType.code == "2D"))
        db.add(CinemaRoom(theater_id=1,name="Room",capacity=1,room_type_id=room_type_id,status="ACTIVE")); db.flush()
        db.add(SeatType(id=1,room_id=1,name="Standard",base_price=75000)); db.flush()
        db.add(Seat(room_id=1,seat_type_id=1,seat_name="A1",status="ACTIVE"))
        db.add(Showtime(film_id=101,format_id=201,room_id=1,show_date=date.today()+timedelta(days=5),
            start_time=__import__('datetime').time(18),end_time=__import__('datetime').time(20),
            catalog_film_snapshot={"id":101,"title":"Independent film","catalog_version":1,"format_ids":[201],"format_name":"2D"}))
        db.commit()


class Peer:
    def __init__(self):
        self.calls = []
        self.snapshots = []
        self.epoch = 0
        self.installed = None
        self.is_open = False
        self.holds = self.pending = self.bookings = self.refs = 0
        self.lose_import_ack = False

    def close(self, show_id, epoch):
        self.calls.append("close")
        assert epoch > self.epoch
        self.epoch, self.is_open = epoch, False

    def state(self, show_id, seat_id=None):
        self.calls.append("state")
        return dict(epoch=self.epoch, is_open=self.is_open,
                    sales_version=self.installed.sales_version if self.installed else 0,
                    digest=self.installed.digest() if self.installed else None,
                    live_holds=self.holds, pending_bookings=self.pending, bookings=self.bookings,
                    seat_references=self.refs, booked_seat_ids=[1] if self.refs else [])

    def install(self, payload, epoch):
        self.calls.append("import")
        assert not self.is_open
        snapshot = SalesSnapshot.model_validate(payload)
        if self.installed and self.installed.sales_version == snapshot.sales_version:
            assert self.installed.digest() == snapshot.digest()
        self.installed = snapshot
        self.snapshots.append(payload)
        if self.lose_import_ack:
            raise RemoteFailure(503, "Lost import ACK")

    def open(self, payload, epoch, *, digest=None):
        self.calls.append("open")
        assert self.installed.sales_version == payload["sales_version"]
        assert self.installed.digest() == (digest or SalesSnapshot.model_validate(payload).digest())
        self.epoch, self.is_open = epoch, True


def mutate(engine, peer, kind, body=None, target_id=1):
    return service.mutate(engine, peer, kind, body or {}, 1, target_id)


@pytest.mark.parametrize("counter", ["holds", "pending"])
def test_close_precedes_conflict_and_price_is_unchanged(cinema_store, counter):
    seed(cinema_store)
    peer = Peer()
    setattr(peer, counter, 1)
    with pytest.raises(HTTPException) as error:
        mutate(cinema_store, peer, "PRICE_UPDATE", dict(room_id=1, name="Standard", base_price="90000"))
    assert error.value.status_code == 409
    assert peer.calls == ["close", "state"]
    with Session(cinema_store) as db:
        assert db.get(SeatType, 1).base_price == 75000
        assert db.get(Showtime, 1).sales_version == 0


@pytest.mark.parametrize("recovery", ["OPEN", "PUBLISH"])
def test_lost_import_ack_recovers_same_committed_price_and_version(cinema_store, recovery):
    seed(cinema_store)
    peer = Peer()
    mutate(cinema_store, peer, "PUBLISH")
    peer.calls.clear()
    peer.lose_import_ack = True
    with pytest.raises(HTTPException) as error:
        mutate(cinema_store, peer, "PRICE_UPDATE", dict(room_id=1, name="Standard", base_price="90000"))
    assert error.value.status_code == 503
    assert peer.calls == ["close", "state", "import"]
    assert not peer.is_open
    with Session(cinema_store) as db:
        show = db.get(Showtime, 1)
        assert db.get(SeatType, 1).base_price == 90000
        assert (show.sales_version, show.sales_acknowledged, show.sales_state) == (2, False, "CLOSED")
    peer.lose_import_ack = False
    mutate(cinema_store, peer, recovery)
    assert peer.calls[-4:] == ["close", "state", "import", "open"]
    assert peer.snapshots[-1] == peer.snapshots[-2]
    assert peer.snapshots[-1]["seats"][0]["price"] == "90000.00"
    with Session(cinema_store) as db:
        show = db.get(Showtime, 1)
        assert (show.sales_version, show.sales_acknowledged, show.sales_state) == (2, True, "OPEN")


@pytest.mark.parametrize("kind", ["SEAT_UPDATE", "SEAT_DELETE"])
def test_referenced_seat_cannot_be_changed(cinema_store, kind):
    seed(cinema_store)
    peer = Peer()
    peer.refs = peer.bookings = 1
    with pytest.raises(HTTPException) as error:
        mutate(cinema_store, peer, kind, dict(seat_name="A1", seat_type_id=1, status="INACTIVE"))
    assert error.value.status_code == 409
    assert peer.calls == ["close", "state"]
    with Session(cinema_store) as db:
        seat = db.get(Seat, 1)
        assert seat.status == "ACTIVE" and seat.deleted_at is None


def test_seat_delete_frees_name_and_capacity_but_preserves_old_id(cinema_store):
    seed(cinema_store)
    peer = Peer()
    mutate(cinema_store, peer, "SEAT_DELETE")
    assert peer.snapshots[-1]["seats"] == []
    for kind, expected in [("SEAT_DELETE", 404), ("PRICE_DELETE", 409)]:
        with pytest.raises(HTTPException) as error:
            mutate(cinema_store, peer, kind)
        assert error.value.status_code == expected
    result = mutate(cinema_store, peer, "SEAT_CREATE", dict(seat_name="A1", seat_type_id=1), None)
    assert result["id"] != 1
    assert peer.snapshots[-1]["seats"][0]["id"] == result["id"]
    with Session(cinema_store) as db:
        assert db.get(Seat, 1).deleted_at is not None


@pytest.mark.parametrize("kind",["capacity","schedule"])
def test_database_serializes_concurrent_constraints(cinema_store,kind):
    seed(cinema_store)
    if kind=="capacity":
        with cinema_store.begin() as conn: conn.execute(text("DELETE FROM seats"))
    barrier=Barrier(2)
    def writer(i):
        with Session(cinema_store) as db:
            barrier.wait(timeout=10)
            try:
                if kind=="capacity": db.add(Seat(room_id=1,seat_type_id=1,seat_name=f"A{i}",status="ACTIVE"))
                else: db.add(Showtime(film_id=101,format_id=201,room_id=1,show_date=date.today()+timedelta(days=6),start_time=__import__('datetime').time(18),end_time=__import__('datetime').time(20)))
                db.commit(); return "ok"
            except IntegrityError: db.rollback(); return "rejected"
    with ThreadPoolExecutor(max_workers=2) as pool: assert sorted(pool.map(writer,[1,2]))==["ok","rejected"]


def test_api_auth_synchronous_price_update_and_open_validation(cinema_store):
    seed(cinema_store)
    state={"user_id":91,"role":"ADMIN","permissions":["rooms.manage","showtimes.manage","seat_types.manage"],"is_active":True}
    settings=Settings(writes_enabled=True)
    app=create_app(settings,engine=cinema_store,auth_transport=httpx.MockTransport(lambda r:httpx.Response(200,json=state)))
    with TestClient(app) as client:
        assert client.get('/admin/rooms').status_code==401
        headers={"Authorization":"Bearer test"}
        assert client.get('/admin/rooms',headers=headers).status_code==200
        assert client.post('/admin/showtimes/1/sales/open',headers=headers).status_code==409
        app.state.clients = Peer()
        result=client.put('/admin/prices/1',headers=headers,json=dict(room_id=1,name="Standard",base_price=90000))
        assert result.status_code == 200 and result.json()["id"] == 1
        assert client.get('/admin/cinema-operations',headers=headers).status_code == 404
        import os
        ai_headers={"X-Service-Key":os.environ["AI_SERVICE_KEY"]}
        assert client.post('/internal/v1/theaters/matches',headers=ai_headers,json={"message":"CGV"}).status_code==200
        assert client.get('/internal/v1/migration/state',headers=ai_headers).status_code==403
        assert client.post('/internal/v1/reporting/snapshots',headers=ai_headers).status_code==403


@pytest.fixture
def cinema_admin_client(cinema_store):
    identity = {
        "user_id": 91,
        "role": "ADMIN",
        "permissions": ["rooms.manage"],
        "is_active": True,
    }
    settings = Settings(writes_enabled=True)
    app = create_app(
        settings,
        engine=cinema_store,
        auth_transport=httpx.MockTransport(lambda _: httpx.Response(200, json=identity)),
    )
    with TestClient(app, headers={"Authorization": "Bearer test"}) as client:
        app.state.clients = Peer()
        yield client, identity, settings


@pytest.mark.parametrize("counter", ["holds", "pending"])
def test_close_sales_succeeds_with_outstanding_booking_work(
    cinema_store, cinema_admin_client, counter
):
    seed(cinema_store)
    client, identity, _ = cinema_admin_client
    identity["permissions"].append("showtimes.manage")
    peer = client.app.state.clients
    path = "/admin/showtimes/1/sales"
    published = client.post(path + "/publish")
    assert published.status_code == 200, published.json()
    assert published.json()["sales_state"] == "OPEN"

    setattr(peer, counter, 1)
    peer.calls.clear()
    response = client.post(path + "/close")

    assert response.status_code == 200, response.json()
    assert response.json()["sales_state"] == "CLOSED"
    assert peer.calls == ["close"]
    assert not peer.is_open
    assert getattr(peer, counter) == 1


def test_room_type_permissions_and_write_guard(cinema_admin_client):
    client, identity, settings = cinema_admin_client
    path = "/admin/room-types"
    body = {"code": "VIP", "name": "VIP"}
    mutations = [
        ("POST", path, body),
        ("PUT", f"{path}/1", body),
        ("DELETE", f"{path}/1", None),
    ]
    for method, url, payload in [("GET", path, None), *mutations]:
        assert client.request(method, url, json=payload, headers={"Authorization": ""}).status_code == 401
    identity["permissions"] = ["seat_types.manage"]
    for method, url, payload in [("GET", path, None), *mutations]:
        assert client.request(method, url, json=payload).status_code == 403
    identity["permissions"] = ["rooms.manage"]
    settings.writes_enabled = False
    assert client.get(path).status_code == 200
    for method, url, payload in mutations:
        assert client.request(method, url, json=payload).status_code == 503


def test_room_type_crud_search_and_validation(cinema_admin_client):
    client, _, _ = cinema_admin_client
    path = "/admin/room-types"
    response = client.post(path, json={"code": " vip ", "name": " Premium Screen "})
    assert response.status_code == 201
    item = response.json()
    assert item == {"id": item["id"], "code": "VIP", "name": "Premium Screen"}
    item_path = f"{path}/{item['id']}"
    assert client.get(path, params={"q": " vIp "}).json() == {"items": [item], "total": 1}
    assert client.get(path, params={"q": "premium", "offset": 1, "limit": 1}).json() == {
        "items": [],
        "total": 1,
    }
    duplicate = client.post(path, json={"code": "vip", "name": "Duplicate"})
    assert duplicate.status_code == 409
    assert duplicate.json() == {"detail": "Mã loại phòng đã tồn tại"}
    assert client.put(item_path, json={"code": "imax", "name": "Duplicate"}).status_code == 409
    for payload in [
        {"code": "", "name": "Valid"},
        {"code": "  ", "name": "Valid"},
        {"code": "VALID", "name": "  "},
        {"code": "VALID", "name": "X" * 51},
        {"code": "ß" * 16, "name": "Valid"},
        {"code": "X" * 31, "name": "Valid"},
    ]:
        assert client.post(path, json=payload).status_code == 422
    updated = {"id": item["id"], "code": "SCREENX", "name": "Immersive"}
    response = client.put(item_path, json={"code": " screenX ", "name": " Immersive "})
    assert response.status_code == 200 and response.json() == updated
    assert updated in client.get("/admin/catalog").json()["room_types"]
    response = client.delete(item_path)
    assert response.status_code == 204 and response.content == b""
    assert client.put(item_path, json={"code": "SCREENX", "name": "Immersive"}).status_code == 404
    assert client.delete(item_path).status_code == 404
    assert client.get(path, params={"q": "immersive"}).json() == {"items": [], "total": 0}


def test_room_type_code_conflict_under_concurrent_create(cinema_admin_client, cinema_store):
    client, _, _ = cinema_admin_client
    barrier = Barrier(2)

    def create(code):
        barrier.wait(timeout=10)
        return client.post("/admin/room-types", json={"code": code, "name": "Premium"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(reply.status_code for reply in pool.map(create, ("VIP", " vip "))) == [201, 409]
    with pytest.raises(IntegrityError):
        with cinema_store.begin() as conn:
            conn.execute(text("INSERT INTO room_types (code, name) VALUES ('vip', 'Duplicate')"))


def test_room_types_for_room_writes_and_publications(cinema_store, cinema_admin_client):
    seed(cinema_store)
    client, _, _ = cinema_admin_client
    type_response = client.post("/admin/room-types", json={"code": "vip", "name": "VIP"})
    assert type_response.status_code == 201
    room_type_id = type_response.json()["id"]
    type_path = f"/admin/room-types/{room_type_id}"
    path = "/admin/rooms"
    body = {"theater_id": 1, "name": "Upgraded room", "capacity": 10}
    for method, url in [("POST", path), ("PUT", f"{path}/1")]:
        for invalid in [{}, {"room_type_id": 0}, {"room_type_id": True}, {"room_type_id": "abc"}]:
            assert client.request(method, url, json={**body, **invalid}).status_code == 422
        assert client.request(method, url, json={**body, "room_type_id": 9999}).status_code == 404

    body["room_type_id"] = room_type_id
    with Session(cinema_store) as db:
        previous_type_id = db.get(CinemaRoom, 1).room_type_id
    response = client.put(f"{path}/1", json=body)
    assert response.status_code == 200
    assert response.json()["room_type_id"] == room_type_id
    assert response.json()["room_type"] == "VIP"
    assert client.get("/cinema-rooms/1").json()["room_type"] == "VIP"
    assert client.get("/cinema-rooms/").json()[0]["room_type"] == "VIP"
    assert client.get("/cinema-rooms/theater/1").json()[0]["room_type"] == "VIP"
    assert client.get(path).json()["items"][0]["room_type_id"] == room_type_id
    assert client.get("/admin/catalog").json()["rooms"][0]["room_type"] == "VIP"
    published = client.app.state.clients.snapshots[-1]
    assert published["room"]["room_type"] == "VIP"
    assert "room_type_id" not in published["room"]

    assert client.delete(type_path).status_code == 409
    response = client.post(path, json={**body, "name": "Additional room"})
    assert response.status_code == 201
    room = response.json()
    assert (room["room_type_id"], room["room_type"]) == (room_type_id, "VIP")
    with Session(cinema_store) as db:
        db.get(CinemaRoom, 1).room_type_id = previous_type_id
        db.get(CinemaRoom, room["id"]).deleted_at = datetime.now(timezone.utc)
        db.commit()
    assert client.delete(type_path).status_code == 409


def test_room_type_delete_serializes_with_room_update(cinema_store, cinema_admin_client):
    seed(cinema_store)
    client, _, _ = cinema_admin_client
    room_type_id = client.post("/admin/room-types", json={"code": "vip", "name": "VIP"}).json()["id"]
    barrier = Barrier(2)

    def submit():
        barrier.wait(timeout=10)
        return client.put(
            "/admin/rooms/1",
            json={"theater_id": 1, "name": "Room", "capacity": 1, "room_type_id": room_type_id},
        ).status_code

    def delete():
        barrier.wait(timeout=10)
        return client.delete(f"/admin/room-types/{room_type_id}").status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        submission = pool.submit(submit)
        deletion = pool.submit(delete)
        assert (submission.result(), deletion.result()) in {(200, 409), (404, 204)}


@pytest.mark.parametrize("reply",[{"acknowledged":True},{"acknowledged":False},{"acknowledged":True,"epoch":2,"digest":"bad","sales_version":1}])
def test_missing_or_incorrect_ack_never_passes(cinema_store,reply):
    seed(cinema_store)
    with Session(cinema_store) as db: payload=service.snapshot(db,db.get(Showtime,1),1).model_dump(mode="json")
    settings=Settings()
    with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,json=reply))) as http:
        with pytest.raises(RemoteFailure): Clients(settings,http).install(payload,2)


def test_database_enforces_intra_room_type(cinema_store):
    seed(cinema_store)
    with Session(cinema_store) as db:
        db.add(CinemaRoom(id=2,theater_id=1,name="Other",capacity=10,room_type_id=db.get(CinemaRoom,1).room_type_id,status="ACTIVE")); db.commit()
    with pytest.raises(IntegrityError):
        with Session(cinema_store) as db:
            db.add(Seat(room_id=2,seat_type_id=1,seat_name="B1",status="ACTIVE")); db.commit()


@pytest.mark.parametrize(
    ("kind", "payload", "target_id"),
    [
        ("SEAT_CREATE", {"seat_name": "A2", "seat_type_id": 2}, None),
        ("SEAT_UPDATE", {"seat_name": "A1", "seat_type_id": 2}, 1),
        ("PRICE_UPDATE", {"room_id": 1, "name": "VIP", "base_price": "90000"}, 2),
    ],
)
def test_mutation_rejects_foreign_room_seat_type(cinema_store, kind, payload, target_id):
    seed(cinema_store)
    with Session(cinema_store) as db:
        room = db.get(CinemaRoom, 1)
        room.capacity = 2
        db.add(CinemaRoom(id=2,theater_id=1,name="Other",capacity=10,room_type_id=room.room_type_id,status="ACTIVE"))
        db.flush()
        db.add(SeatType(id=2, room_id=2, name="Standard", base_price=75000))
        db.commit()
        with pytest.raises(HTTPException) as error:
            mutate(cinema_store, Peer(), kind, payload, target_id)
        assert error.value.status_code == 400


def test_showtime_create_and_update_validate_catalog_and_publish(cinema_store):
    seed(cinema_store)
    show_day = date.today() + timedelta(days=6)
    film_payload = {
        "id": 102,
        "title": "New Release",
        "catalog_version": 3,
        "format_ids": [201, 202],
        "formats": ["2D", "IMAX"],
        "release_date": (date.today() + timedelta(days=1)).isoformat(),
        "end_date": (date.today() + timedelta(days=30)).isoformat(),
        "duration_minutes": 120,
    }

    class CatalogBatchPeer(Peer):
        def __init__(self):
            super().__init__()
            self.catalog_calls = []

        def catalog(self, method, path, *, json):
            self.catalog_calls.append((method, path, json))
            return [dict(film_payload)]

    peer = CatalogBatchPeer()
    with Session(cinema_store) as db:
        create_body = dict(
            film_id=102,
            format_id=202,
            room_id=1,
            show_date=show_day.isoformat(),
            start_time="18:00",
            end_time="20:00",
        )
        created = mutate(cinema_store, peer, "SHOW_CREATE", create_body, None)
        show = db.get(Showtime, created["id"])
        assert show is not None
        assert show.catalog_film_snapshot["id"] == 102
        assert show.catalog_film_snapshot["format_name"] == "IMAX"
        assert (show.sales_state, show.sales_version) == ("OPEN", 1)
        assert peer.snapshots[-1]["film"]["format_name"] == "IMAX"
        assert "catalog_binding_id" not in peer.snapshots[-1]

        update_body = dict(
            film_id=102,
            format_id=201,
            room_id=1,
            show_date=show_day.isoformat(),
            start_time="19:00",
            end_time="21:30",
        )
        result = mutate(cinema_store, peer, "SHOW_UPDATE", update_body, show.id)
        db.expire_all()
        updated = db.get(Showtime, result["id"])
        assert updated.catalog_film_snapshot["format_name"] == "2D"
        assert (updated.sales_state, updated.sales_version) == ("OPEN", 2)
    assert peer.catalog_calls == [
        ("POST", "/films/batch", {"ids": [102], "include_retired": False}),
        ("POST", "/films/batch", {"ids": [102], "include_retired": False}),
    ]


@pytest.mark.parametrize(
    "catalog_reply",
    [
        [],
        RemoteFailure(404, "Phim không tồn tại"),
        [
            {
                "id": 101,
                "title": "Test film",
                "catalog_version": 1,
                "format_ids": [201],
                "formats": ["2D"],
                "release_date": (date.today() + timedelta(days=1)).isoformat(),
                "end_date": (date.today() + timedelta(days=30)).isoformat(),
                "duration_minutes": 120,
            }
        ],
        [
            {
                "id": 101,
                "title": "Test film",
                "catalog_version": 1,
                "format_ids": [201, 202],
                "formats": ["2D", "IMAX"],
                "release_date": (date.today() + timedelta(days=10)).isoformat(),
                "end_date": (date.today() + timedelta(days=30)).isoformat(),
                "duration_minutes": 120,
            }
        ],
        [
            {
                "id": 101,
                "title": "Test film",
                "catalog_version": 1,
                "format_ids": [201, 202],
                "formats": ["2D", "IMAX"],
                "release_date": (date.today() - timedelta(days=10)).isoformat(),
                "end_date": (date.today() + timedelta(days=2)).isoformat(),
                "duration_minutes": 120,
            }
        ],
        [
            {
                "id": 101,
                "title": "Test film",
                "catalog_version": 1,
                "format_ids": [201, 202],
                "formats": ["2D", "IMAX"],
                "release_date": (date.today() + timedelta(days=1)).isoformat(),
                "end_date": (date.today() + timedelta(days=30)).isoformat(),
                "duration_minutes": 150,
            }
        ],
    ],
    ids=["missing_or_retired", "remote_404", "wrong_format", "before_release", "after_end_date", "too_short"],
)
def test_showtime_rejected_by_catalog_fails_and_releases_room(cinema_store, catalog_reply):
    seed(cinema_store)

    class RejectingPeer(Peer):
        def catalog(self, *args, **kwargs):
            if isinstance(catalog_reply, Exception):
                raise catalog_reply
            return catalog_reply

    with Session(cinema_store) as db:
        body = dict(
            film_id=101,
            format_id=202 if catalog_reply and not isinstance(catalog_reply, Exception) and 202 not in catalog_reply[0]["format_ids"] else 201,
            room_id=1,
            show_date=(date.today() + timedelta(days=6)).isoformat(),
            start_time="18:00",
            end_time="20:00",
        )
        with pytest.raises(HTTPException) as error:
            mutate(cinema_store, RejectingPeer(), "SHOW_CREATE", body, None)
        assert 400 <= error.value.status_code < 500
        assert len(db.scalars(select(Showtime)).all()) == 1


def test_internal_film_showtime_references_auth_and_excludes_soft_deleted(cinema_store):
    from cinema_platform.auth import hash_service_key

    seed(cinema_store)
    with Session(cinema_store) as db:
        db.add(
            Showtime(
                film_id=101,
                format_id=202,
                room_id=1,
                show_date=date.today() + timedelta(days=7),
                start_time=__import__("datetime").time(20),
                end_time=__import__("datetime").time(22),
                status="CANCELLED",
            )
        )
        db.add(
            Showtime(
                film_id=101,
                format_id=201,
                room_id=1,
                show_date=date.today() + timedelta(days=8),
                start_time=__import__("datetime").time(14),
                end_time=__import__("datetime").time(16),
                deleted_at=datetime.now(timezone.utc),
            )
        )
        db.add(
            Showtime(
                film_id=999,
                format_id=201,
                room_id=1,
                show_date=date.today() + timedelta(days=9),
                start_time=__import__("datetime").time(14),
                end_time=__import__("datetime").time(16),
            )
        )
        db.commit()

    catalog_key = "catalog-" + "x" * 32
    ai_key = "ai-" + "y" * 32
    settings = Settings(
        writes_enabled=True,
        caller_key_hashes={
            "catalog": hash_service_key(catalog_key),
            "ai": hash_service_key(ai_key),
        },
    )
    app = create_app(
        settings,
        engine=cinema_store,
        auth_transport=httpx.MockTransport(lambda _: httpx.Response(200, json={})),
    )
    with TestClient(app) as client:
        path = "/internal/v1/films/101/showtimes/references"
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"X-Service-Key": "short"}).status_code == 401
        assert client.get(path, headers={"X-Service-Key": ai_key}).status_code == 403
        res = client.get(path, headers={"X-Service-Key": catalog_key})
        assert res.status_code == 200
        payload = res.json()
        assert payload["film_id"] == 101
        assert len(payload["references"]) == 2
        assert [ref["showtime_id"] for ref in payload["references"]] == [1, 2]
        assert payload["references"][0] == {
            "showtime_id": 1,
            "format_id": 201,
            "show_date": (date.today() + timedelta(days=5)).isoformat(),
            "start_time": "18:00:00",
            "end_time": "20:00:00",
            "status": "ACTIVE",
        }
        assert payload["references"][1] == {
            "showtime_id": 2,
            "format_id": 202,
            "show_date": (date.today() + timedelta(days=7)).isoformat(),
            "start_time": "20:00:00",
            "end_time": "22:00:00",
            "status": "CANCELLED",
        }


@pytest.mark.parametrize(
    "bad_film",
    [
        {
            "id": 101,
            "title": "",
            "catalog_version": 1,
            "format_ids": [201],
            "formats": ["2D"],
            "release_date": (date.today() + timedelta(days=1)).isoformat(),
            "end_date": (date.today() + timedelta(days=30)).isoformat(),
            "duration_minutes": 120,
        },
        {
            "id": 101,
            "title": "Film",
            "catalog_version": 0,
            "format_ids": [201],
            "formats": ["2D"],
            "release_date": (date.today() + timedelta(days=1)).isoformat(),
            "end_date": (date.today() + timedelta(days=30)).isoformat(),
            "duration_minutes": 120,
        },
        {
            "id": 101,
            "title": "Film",
            "format_ids": [201],
            "formats": ["2D"],
            "release_date": (date.today() + timedelta(days=1)).isoformat(),
            "end_date": (date.today() + timedelta(days=30)).isoformat(),
            "duration_minutes": 120,
        },
        {
            "id": 101,
            "title": "Film",
            "catalog_version": 1,
            "format_ids": "2D",
            "formats": ["2D"],
            "release_date": (date.today() + timedelta(days=1)).isoformat(),
            "end_date": (date.today() + timedelta(days=30)).isoformat(),
            "duration_minutes": 120,
        },
        {
            "id": 101,
            "title": "Film",
            "catalog_version": 1,
            "format_ids": [201],
            "formats": ["2D"],
            "release_date": "",
            "end_date": (date.today() + timedelta(days=30)).isoformat(),
            "duration_minutes": 120,
        },
        {
            "id": 101,
            "title": "Film",
            "catalog_version": 1,
            "format_ids": [201],
            "formats": ["2D"],
            "release_date": "bad-date",
            "end_date": (date.today() + timedelta(days=30)).isoformat(),
            "duration_minutes": 120,
        },
        {
            "id": 101,
            "title": "Film",
            "catalog_version": 1,
            "format_ids": [201],
            "formats": ["2D"],
            "release_date": (date.today() + timedelta(days=1)).isoformat(),
            "end_date": (date.today() + timedelta(days=30)).isoformat(),
            "duration_minutes": "120",
        },
        {
            "id": 101,
            "title": "Film",
            "catalog_version": 1,
            "format_ids": [201],
            "formats": ["2D"],
            "release_date": (date.today() + timedelta(days=1)).isoformat(),
            "end_date": (date.today() + timedelta(days=30)).isoformat(),
            "duration_minutes": True,
        },
    ],
    ids=[
        "empty_title",
        "zero_catalog_version",
        "missing_catalog_version",
        "non_list_format_ids",
        "empty_release_date",
        "bad_release_date",
        "string_duration_minutes",
        "bool_duration_minutes",
    ],
)
def test_malformed_catalog_batch_payload_returns_503(cinema_store, bad_film):
    seed(cinema_store)

    class MalformedPeer(Peer):
        def catalog(self, *args, **kwargs):
            return [dict(bad_film)]

    with Session(cinema_store) as db:
        body = dict(
            film_id=101,
            format_id=201,
            room_id=1,
            show_date=(date.today() + timedelta(days=6)).isoformat(),
            start_time="18:00",
            end_time="20:00",
        )
        with pytest.raises(HTTPException) as error:
            mutate(cinema_store, MalformedPeer(), "SHOW_CREATE", body, None)
        assert error.value.status_code == 503


@pytest.mark.parametrize("cinema_store", ["cinema_002"], indirect=True)
def test_retry_migration_preserves_existing_work_and_makes_it_due(cinema_store):
    with cinema_store.begin() as conn:
        conn.execute(text("INSERT INTO theaters (id, name, address, city) VALUES (1, 'Cinema', 'Test', 'Test')"))
        conn.execute(text("INSERT INTO cinema_rooms (id, theater_id, name, capacity, status, operation_id) "
                          "VALUES (1, 1, 'Room', 1, 'ACTIVE', 'existing')"))
        conn.execute(text("INSERT INTO cinema_operations (id, room_id, kind, payload, progress, phase, status, message, actor_id, created_at, updated_at) "
                          "VALUES ('existing', 1, 'PRICE_UPDATE', '{}', CAST(:progress AS json), "
                          "'PUBLISHING', 'RETRY', 'Lost ACK', 91, now(), now())"),
                     {"progress": '{"rooms":[1],"import:2":7}'})
    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "cinema_003")
    with cinema_store.connect() as conn:
        row = conn.execute(text("SELECT phase, status, retry_count, next_retry_at, progress FROM cinema_operations")).one()
        assert row[:4] == ("PUBLISHING", "RETRY", 0, None)
        assert row.progress == {"rooms": [1], "import:2": 7}
        assert conn.scalar(text("SELECT operation_id FROM cinema_rooms")) == "existing"


@pytest.mark.parametrize("cinema_store", ["cinema_006"], indirect=True)
def test_cinema_007_migration_closes_legacy_finalize_and_compensating_operations(cinema_store):
    with cinema_store.begin() as conn:
        room_type_id = conn.execute(text("SELECT id FROM room_types WHERE code = '2D'")).scalar_one()
        conn.execute(text("INSERT INTO theaters (id, name, address, city) VALUES (1, 'Cinema', 'Test', 'Test')"))
        conn.execute(
            text(
                "INSERT INTO cinema_rooms (id, theater_id, name, capacity, room_type_id, status, operation_id) "
                "VALUES (1, 1, 'Room 1', 10, :room_type_id, 'ACTIVE', 'op-finalize'), "
                "(2, 1, 'Room 2', 10, :room_type_id, 'ACTIVE', 'op-compensate')"
            ),
            {"room_type_id": room_type_id},
        )
        conn.execute(
            text(
                "INSERT INTO cinema_operations "
                "(id, room_id, kind, target_id, payload, progress, phase, status, message, actor_id, retry_count, next_retry_at, created_at, updated_at) "
                "VALUES "
                "('op-finalize', 1, 'SHOW_CREATE', 1, '{}', '{\"rooms\":[1]}', 'CATALOG_FINALIZE', 'RETRY', 'Finalizing', 91, 2, now(), now(), now()), "
                "('op-compensate', 2, 'SHOW_CREATE', 2, '{}', '{\"rooms\":[2],\"failure\":\"Catalog failure\"}', 'COMPENSATING', 'NEEDS_ATTENTION', 'Compensating', 91, 3, now(), now(), now())"
            )
        )
    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "cinema_007")
    with cinema_store.connect() as conn:
        rows = conn.execute(text("SELECT phase, status, retry_count, next_retry_at, message FROM cinema_operations ORDER BY id")).all()
        assert rows[0][1:] == ("FAILED", 0, None, "Catalog failure")
        assert rows[1][:4] == ("DONE", "DONE", 0, None)
        assert conn.execute(text("SELECT operation_id FROM cinema_rooms")).scalars().all() == [None, None]

@pytest.mark.parametrize("kind", ["SHOW_DELETE", "SHOW_UPDATE"])
def test_order_history_guards_showtime_mutations(cinema_store, kind):
    seed(cinema_store)
    peer = Peer()
    peer.bookings = 1
    body = dict(film_id=101, format_id=201, room_id=1,
                show_date=(date.today() + timedelta(days=10)).isoformat(),
                start_time="18:30", end_time="20:30")
    with pytest.raises(HTTPException) as error:
        mutate(cinema_store, peer, kind, body)
    assert error.value.status_code == 409
    assert peer.calls == ["close", "state"]
    with Session(cinema_store) as db:
        show = db.get(Showtime, 1)
        assert show.deleted_at is None and show.sales_version == 0


def test_open_uses_acknowledged_booking_digest_after_schema_upgrade(cinema_store):
    seed(cinema_store)
    with Session(cinema_store) as db:
        show = db.get(Showtime, 1)
        show.sales_acknowledged, show.sales_version = True, 1
        legacy = service.snapshot(db, show, 1).model_dump(mode="json")
        legacy["room"]["room_type"] = None
        db.commit()
    peer = Peer()
    peer.installed = SalesSnapshot.model_validate(legacy)
    mutate(cinema_store, peer, "OPEN")
    assert peer.calls == ["close", "state", "open"]
    assert peer.is_open

def test_can_finish_publishing_a_deleted_show_after_lost_ack(cinema_store, cinema_admin_client):
    seed(cinema_store)
    client, identity, _ = cinema_admin_client
    identity["permissions"].append("showtimes.manage")
    peer = client.app.state.clients
    path = "/admin/showtimes/1"
    assert client.post(path + "/sales/publish").status_code == 200
    peer.lose_import_ack = True
    assert client.delete(path).status_code == 503
    assert not peer.is_open
    pending, = client.get("/admin/showtimes").json()["items"]
    assert pending["id"] == 1 and pending["deletion_pending"]
    peer.lose_import_ack = False
    assert client.post(path + "/sales/open").status_code == 404
    assert client.post(path + "/sales/publish").status_code == 200
    assert peer.snapshots[-2] == peer.snapshots[-1]
    assert peer.snapshots[-1]["status"] == "CANCELLED" and not peer.is_open
    assert client.get("/admin/showtimes").json()["items"] == []
