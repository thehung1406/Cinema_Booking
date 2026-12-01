from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Barrier
from uuid import uuid4
import httpx
import pytest
from alembic import command
from alembic.config import Config
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError,DBAPIError
from cinema_service.models import Theater,CinemaRoom,RoomType,SeatType,Seat,Showtime,Publication,Operation
from cinema_service import service
from cinema_service.clients import Clients,RemoteFailure
from cinema_service.config import Settings
from cinema_service.contracts import SalesSnapshot
from cinema_service.main import create_app
from cinema_service.worker import due_operation_ids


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
        self.holds=0; self.bookings=0; self.refs=0; self.fail_import=False; self.opened=[]; self.versions=[]; self.closed=[]
    def close(self,show_id,epoch): self.closed.append((show_id,epoch))
    def state(self,*args): return dict(live_holds=self.holds,pending_bookings=0,bookings=self.bookings,seat_references=self.refs,booked_seat_ids=[])
    def install(self,payload,epoch):
        self.versions.append(payload["sales_version"])
        if self.fail_import: raise RemoteFailure(503,"Lost ACK")
    def open(self,payload,epoch): self.opened.append((payload["sales_version"],epoch))
    def catalog(self,*args,**kwargs): return {}


class Clock:
    def __init__(self, monkeypatch):
        self.now = datetime.now(timezone.utc)
        monkeypatch.setattr(service, "utcnow", lambda: self.now)

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)


def test_operation_drains_holds_retries_exact_publication_and_opens_only_after_ack(cinema_store, monkeypatch):
    seed(cinema_store); peer=Peer(); peer.holds=1
    clock = Clock(monkeypatch)
    with Session(cinema_store) as db:
        op_id=service.create_operation(db,"PRICE_UPDATE",dict(room_id=1,name="Standard",base_price="90000.00"),1,1,91)
    service.execute(cinema_store,op_id,peer)
    with Session(cinema_store) as db:
        op=db.get(Operation,op_id)
        assert (op.status,op.phase)==("WAITING","DRAINING")
        assert db.get(SeatType,1).base_price==75000
        with pytest.raises(HTTPException): service.create_operation(db,"CLOSE",{},1,1,91)
    peer.holds=0; peer.fail_import=True
    service.execute(cinema_store,op_id,peer)
    with Session(cinema_store) as db:
        assert db.get(Operation,op_id).status=="RETRY"
        pub=db.get(Publication,(1,1)); digest=pub.digest
        assert pub.snapshot["seats"][0]["price"]=="90000.00" and not pub.acknowledged
    assert not peer.opened
    peer.fail_import=False; service.execute(cinema_store,op_id,peer)
    assert peer.versions == [1]
    clock.advance(2)
    service.execute(cinema_store,op_id,peer)
    with Session(cinema_store) as db:
        assert db.get(Operation,op_id).status=="DONE"
        assert db.get(CinemaRoom,1).operation_id is None
        assert db.get(Publication,(1,1)).digest==digest
        assert db.get(Showtime,1).sales_state=="OPEN"
    assert peer.versions==[1,1] and len(peer.opened)==1
    service.execute(cinema_store,op_id,peer)
    assert len(peer.opened)==1


def test_retry_budget_parks_applied_work_and_admin_resumes_same_publication(cinema_store, monkeypatch):
    seed(cinema_store)
    clock = Clock(monkeypatch)
    peer = Peer()
    peer.fail_import = True
    with Session(cinema_store) as db:
        op_id = service.create_operation(db, "PRICE_UPDATE", dict(room_id=1, name="Standard", base_price="80000"), 1, 1, 91)
    for index, delay in enumerate((2, 4, 8, 16, 32), start=1):
        service.execute(cinema_store, op_id, peer)
        with Session(cinema_store) as db:
            op = db.get(Operation, op_id)
            assert (op.status, op.phase, op.retry_count) == ("RETRY", "PUBLISHING", index)
            assert op.next_retry_at == clock.now + timedelta(seconds=delay)
            assert op_id not in due_operation_ids(db, clock.now)
            assert op_id in due_operation_ids(db, op.next_retry_at)
        clock.advance(delay)
    service.execute(cinema_store, op_id, peer)
    with Session(cinema_store) as db:
        op = db.get(Operation, op_id)
        assert (op.status, op.phase, op.retry_count, op.next_retry_at) == ("NEEDS_ATTENTION", "PUBLISHING", 5, None)
        assert db.get(CinemaRoom, 1).operation_id == op_id
        assert op_id not in due_operation_ids(db, clock.now)
        progress, result = op.progress, op.result
        digest = db.get(Publication, (1, 1)).digest
        assert db.get(SeatType, 1).base_price == 80000
        with pytest.raises(HTTPException, match="Phòng đang có tác vụ"):
            service.create_operation(db, "CLOSE", {}, 1, 1, 91)
    clock.advance(1000)
    service.execute(cinema_store, op_id, peer)
    assert peer.versions == [1] * 6

    identity = {"user_id": 99, "role": "ADMIN", "permissions": ["rooms.manage"], "is_active": True}
    app = create_app(Settings(writes_enabled=True), engine=cinema_store,
                     auth_transport=httpx.MockTransport(lambda _: httpx.Response(200, json=identity)))
    headers = {"Authorization": "Bearer test"}
    path = f"/admin/cinema-operations/{op_id}"
    with TestClient(app) as client:
        assert client.post(path + "/retry").status_code == 401
        assert client.post(path + "/retry", headers=headers).status_code == 403
        assert client.get("/admin/cinema-operations", headers=headers).json() == {"items": []}
        identity["permissions"] = ["seat_types.manage"]
        assert client.post("/admin/cinema-operations/absent/retry", headers=headers).status_code == 404
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: client.post(path + "/retry", headers=headers), range(2)))
        assert sorted(reply.status_code for reply in replies) == [200, 409]
        accepted = next(reply.json() for reply in replies if reply.status_code == 200)
        assert (accepted["operation_id"], accepted["status"], accepted["retry_count"], accepted["next_retry_at"]) == (op_id, "RETRY", 0, None)
    with Session(cinema_store) as db:
        op = db.get(Operation, op_id)
        assert (op.phase, op.progress, op.result, op.actor_id) == ("PUBLISHING", progress, result, 91)
    peer.fail_import = False
    service.execute(cinema_store, op_id, peer)
    with Session(cinema_store) as db:
        assert db.get(Operation, op_id).status == "DONE"
        assert db.get(CinemaRoom, 1).operation_id is None
        assert db.get(Publication, (1, 1)).digest == digest
        assert db.get(Showtime, 1).sales_version == 1
    assert peer.versions == [1] * 7
    assert peer.closed == [(1, 1)]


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
    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")
    with Session(cinema_store) as db:
        op = db.get(Operation, "existing")
        assert (op.phase, op.status, op.retry_count, op.next_retry_at) == ("PUBLISHING", "RETRY", 0, None)
        assert op.progress == {"rooms": [1], "import:2": 7}
        assert db.get(CinemaRoom, 1).operation_id == op.id
        assert due_operation_ids(db, datetime.now(timezone.utc)) == [op.id]


@pytest.mark.parametrize("kind", ["SEAT_UPDATE", "SEAT_DELETE"])
def test_paid_or_referenced_seat_cannot_be_changed_after_drain(cinema_store, kind):
    seed(cinema_store); peer=Peer(); peer.holds=1
    with Session(cinema_store) as db:
        op_id=service.create_operation(db,kind,dict(seat_name="A1",seat_type_id=1,status="INACTIVE"),1,1,91)
    service.execute(cinema_store,op_id,peer)
    peer.holds=0; peer.refs=1; peer.bookings=1
    service.execute(cinema_store,op_id,peer)
    with Session(cinema_store) as db:
        assert db.get(Operation,op_id).status=="FAILED"
        assert db.get(Seat,1).status=="ACTIVE"
        assert db.get(Seat,1).deleted_at is None
        assert db.get(Showtime,1).sales_state=="CLOSED"
    assert not peer.opened


def test_seat_delete_keeps_history_and_allows_same_name_at_capacity(cinema_store):
    seed(cinema_store)
    peer = Peer()
    with Session(cinema_store) as db:
        publish_id = service.create_operation(db, "PUBLISH", {}, 1, 1, 91)
    service.execute(cinema_store, publish_id, peer)
    with Session(cinema_store) as db:
        old = db.get(Publication, (1, 1))
        old_snapshot, old_digest = old.snapshot, old.digest
        delete_id = service.create_operation(db, "SEAT_DELETE", {}, 1, 1, 91)
    service.execute(cinema_store, delete_id, peer)
    with Session(cinema_store) as db:
        assert db.get(Operation, delete_id).status == "DONE"
        tombstone = db.get(Seat, 1)
        assert (tombstone.seat_name, tombstone.seat_type_id) == ("A1", 1)
        assert tombstone.deleted_at is not None
        new_snapshot = db.get(Publication, (1, 2)).snapshot
        assert (new_snapshot["seat_count"], new_snapshot["seats"]) == (0, [])
        operations = [
            ("SEAT_DELETE", {}, 404),
            ("SEAT_UPDATE", dict(seat_name="A1", seat_type_id=1), 404),
            ("PRICE_DELETE", {}, 409),
        ]
        for kind, body, status in operations:
            with pytest.raises(HTTPException) as error:
                service.create_operation(db, kind, body, 1, 1, 91)
            assert error.value.status_code == status
            db.rollback()
        create_id = service.create_operation(db, "SEAT_CREATE", dict(seat_name="A1", seat_type_id=1), 1, None, 91)
    service.execute(cinema_store, create_id, peer)
    with Session(cinema_store) as db:
        op = db.get(Operation, create_id)
        assert op.status == "DONE" and op.target_id != 1
        assert db.get(Seat, op.target_id).deleted_at is None
        new_seat, = db.get(Publication, (1, 3)).snapshot["seats"]
        assert (new_seat["id"], new_seat["seat_name"]) == (op.target_id, "A1")
        old = db.get(Publication, (1, 1))
        assert (old.snapshot, old.digest) == (old_snapshot, old_digest)
        assert old.snapshot["seats"][0]["id"] == 1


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


def test_api_auth_accepted_state_and_open_validation(cinema_store):
    seed(cinema_store)
    state={"user_id":91,"role":"ADMIN","permissions":["rooms.manage","showtimes.manage","seat_types.manage"],"is_active":True}
    settings=Settings(writes_enabled=True)
    app=create_app(settings,engine=cinema_store,auth_transport=httpx.MockTransport(lambda r:httpx.Response(200,json=state)))
    with TestClient(app) as client:
        assert client.get('/admin/rooms').status_code==401
        headers={"Authorization":"Bearer test"}
        assert client.get('/admin/rooms',headers=headers).status_code==200
        assert client.post('/admin/showtimes/1/sales/open',headers=headers).status_code==409
        result=client.put('/admin/prices/1',headers=headers,json=dict(room_id=1,name="Standard",base_price=90000))
        assert result.status_code==202 and result.json()["status"]=="PENDING"
        assert client.get('/admin/cinema-operations/'+result.json()["operation_id"],headers=headers).json()["status"]=="PENDING"
        state["permissions"]=[]
        assert client.get('/admin/cinema-operations',headers=headers).status_code==403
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
        yield client, identity, settings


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
    with Session(cinema_store) as db:
        old = service.snapshot(db, db.get(Showtime, 1), 1).model_dump(mode="json")
        old["room"]["room_type"] = None
        old_digest = SalesSnapshot.model_validate(old).digest()
        db.add(Publication(showtime_id=1, sales_version=1, digest=old_digest, snapshot=old))
        db.get(Showtime, 1).sales_version = 1
        db.commit()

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
        assert db.scalars(select(Operation)).all() == []
        previous_type_id = db.get(CinemaRoom, 1).room_type_id
    response = client.put(f"{path}/1", json=body)
    assert response.status_code == 202
    operation_id = response.json()["operation_id"]
    assert client.delete(type_path).status_code == 409
    with Session(cinema_store) as db:
        assert db.get(CinemaRoom, 1).room_type_id == previous_type_id
        assert db.get(Operation, operation_id).payload["room_type_id"] == room_type_id

    peer = Peer()
    service.execute(cinema_store, operation_id, peer)
    operation = client.get(f"/admin/cinema-operations/{operation_id}").json()
    assert operation["status"] == "DONE"
    assert operation["result"]["room_type_id"] == room_type_id
    assert operation["result"]["room_type"] == "VIP"
    assert client.get("/cinema-rooms/1").json()["room_type"] == "VIP"
    assert client.get("/cinema-rooms/").json()[0]["room_type"] == "VIP"
    assert client.get("/cinema-rooms/theater/1").json()[0]["room_type"] == "VIP"
    assert client.get(path).json()["items"][0]["room_type_id"] == room_type_id
    assert client.get("/admin/catalog").json()["rooms"][0]["room_type"] == "VIP"
    with Session(cinema_store) as db:
        previous_pub = db.get(Publication, (1, 1))
        current_pub = db.get(Publication, (1, 2))
        assert (previous_pub.snapshot, previous_pub.digest) == (old, old_digest)
        assert current_pub.snapshot["room"]["room_type"] == "VIP"
        assert "room_type_id" not in current_pub.snapshot["room"]
        assert current_pub.acknowledged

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
        assert (submission.result(), deletion.result()) in {(202, 409), (404, 204)}


@pytest.mark.parametrize("reply",[{"acknowledged":True},{"acknowledged":False},{"acknowledged":True,"epoch":2,"digest":"bad","sales_version":1}])
def test_missing_or_incorrect_ack_never_passes(cinema_store,reply):
    seed(cinema_store)
    with Session(cinema_store) as db: payload=service.snapshot(db,db.get(Showtime,1),1).model_dump(mode="json")
    settings=Settings()
    with httpx.Client(transport=httpx.MockTransport(lambda r:httpx.Response(200,json=reply))) as http:
        with pytest.raises(RemoteFailure): Clients(settings,http).install(payload,2)


def test_database_publication_immutability_and_intra_room_type(cinema_store):
    seed(cinema_store)
    with Session(cinema_store) as db:
        pub=service.snapshot(db,db.get(Showtime,1),1)
        db.add(Publication(showtime_id=1,sales_version=1,snapshot=pub.model_dump(mode="json"),digest=pub.digest())); db.commit()
    with pytest.raises(DBAPIError):
        with cinema_store.begin() as conn: conn.execute(text("UPDATE sales_publications SET digest='changed'"))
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
def test_create_operation_rejects_foreign_room_seat_type(cinema_store, kind, payload, target_id):
    seed(cinema_store)
    with Session(cinema_store) as db:
        room = db.get(CinemaRoom, 1)
        room.capacity = 2
        db.add(CinemaRoom(id=2,theater_id=1,name="Other",capacity=10,room_type_id=room.room_type_id,status="ACTIVE"))
        db.flush()
        db.add(SeatType(id=2, room_id=2, name="Standard", base_price=75000))
        db.commit()
        with pytest.raises(HTTPException) as error:
            service.create_operation(db, kind, payload, 1, target_id, 91)
        assert error.value.status_code == 400
        assert db.scalars(select(Operation)).all() == []
        assert db.get(CinemaRoom, 1).operation_id is None
        assert db.get(CinemaRoom, 2).operation_id is None


def test_showtime_create_and_update_validate_catalog_batch_and_complete_to_done(cinema_store):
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
        create_op_id = service.create_operation(db, "SHOW_CREATE", create_body, 1, None, 91)
    service.execute(cinema_store, create_op_id, peer)
    with Session(cinema_store) as db:
        op = db.get(Operation, create_op_id)
        assert (op.status, op.phase) == ("DONE", "DONE")
        assert db.get(CinemaRoom, 1).operation_id is None
        show = db.get(Showtime, op.target_id)
        assert show is not None
        assert show.catalog_film_snapshot["id"] == 102
        assert show.catalog_film_snapshot["format_name"] == "IMAX"
        assert (show.sales_state, show.sales_version) == ("OPEN", 1)
        pub = db.get(Publication, (show.id, 1))
        assert pub.snapshot["film"]["format_name"] == "IMAX"
        assert "catalog_binding_id" not in pub.snapshot

        update_body = dict(
            film_id=102,
            format_id=201,
            room_id=1,
            show_date=show_day.isoformat(),
            start_time="19:00",
            end_time="21:30",
        )
        update_op_id = service.create_operation(db, "SHOW_UPDATE", update_body, 1, show.id, 91)
    service.execute(cinema_store, update_op_id, peer)
    with Session(cinema_store) as db:
        op = db.get(Operation, update_op_id)
        assert (op.status, op.phase) == ("DONE", "DONE")
        assert db.get(CinemaRoom, 1).operation_id is None
        updated = db.get(Showtime, op.target_id)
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
        op_id = service.create_operation(db, "SHOW_CREATE", body, 1, None, 91)
    service.execute(cinema_store, op_id, RejectingPeer())
    with Session(cinema_store) as db:
        op = db.get(Operation, op_id)
        assert (op.status, op.phase) == ("FAILED", "APPLYING")
        assert db.get(CinemaRoom, 1).operation_id is None
        assert len(db.scalars(select(Showtime)).all()) == 1
        assert db.scalars(select(Publication)).all() == []


def test_database_exclusion_rejection_fails_showtime_and_releases_room(cinema_store):
    seed(cinema_store)
    show_day = date.today() + timedelta(days=6)

    class ConcurrentConflictPeer(Peer):
        def catalog(self, method, path, *, json):
            # Concurrent writer commits after Cinema's preflight check; DB exclusion must reject.
            with Session(cinema_store) as db:
                db.add(
                    Showtime(
                        room_id=1,
                        film_id=101,
                        format_id=201,
                        show_date=show_day,
                        start_time=__import__("datetime").time(18),
                        end_time=__import__("datetime").time(20),
                    )
                )
                db.commit()
            return [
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
            ]

    with Session(cinema_store) as db:
        body = dict(
            film_id=101,
            format_id=201,
            room_id=1,
            show_date=show_day.isoformat(),
            start_time="18:00",
            end_time="20:00",
        )
        op_id = service.create_operation(db, "SHOW_CREATE", body, 1, None, 91)
    service.execute(cinema_store, op_id, ConcurrentConflictPeer())
    with Session(cinema_store) as db:
        op = db.get(Operation, op_id)
        assert (op.status, op.phase) == ("FAILED", "APPLYING")
        assert db.get(CinemaRoom, 1).operation_id is None
        assert len(db.scalars(select(Showtime)).all()) == 2
        assert db.scalars(select(Publication)).all() == []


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


def test_database_integrity_failure_after_apply_parks_without_releasing_room(cinema_store):
    seed(cinema_store)

    class BrokenPublish(Peer):
        def install(self, payload, epoch):
            raise IntegrityError("publication update", None, RuntimeError("constraint failed"))

    with Session(cinema_store) as db:
        op_id = service.create_operation(db, "PRICE_UPDATE", dict(room_id=1, name="Standard", base_price="80000"), 1, 1, 91)
    service.execute(cinema_store, op_id, BrokenPublish())
    with Session(cinema_store) as db:
        op = db.get(Operation, op_id)
        assert (op.status, op.phase, op.retry_count) == ("NEEDS_ATTENTION", "PUBLISHING", 0)
        assert db.get(CinemaRoom, 1).operation_id == op_id
        assert db.get(SeatType, 1).base_price == 80000


def test_expired_lost_open_ack_is_fenced_by_a_persisted_close_epoch(cinema_store, monkeypatch):
    seed(cinema_store)
    clock = Clock(monkeypatch)

    class LostOpenAndClose(Peer):
        def open(self, payload, epoch):
            super().open(payload, epoch)
            raise RemoteFailure(503, "Lost OPEN ACK")

        def close(self, show_id, epoch):
            super().close(show_id, epoch)
            if len(self.closed) == 2:
                raise RemoteFailure(503, "Lost CLOSE ACK")

    peer = LostOpenAndClose()
    with Session(cinema_store) as db:
        op_id = service.create_operation(db, "PRICE_UPDATE", dict(room_id=1, name="Standard", base_price="80000"), 1, 1, 91)
    service.execute(cinema_store, op_id, peer)
    monkeypatch.setattr(service, "may_open", lambda _: False)
    clock.advance(2)
    service.execute(cinema_store, op_id, peer)
    clock.advance(4)
    service.execute(cinema_store, op_id, peer)
    assert peer.opened == [(1, 3)]
    assert peer.closed == [(1, 1), (1, 4), (1, 4)]
    with Session(cinema_store) as db:
        op = db.get(Operation, op_id)
        assert op.status == "DONE" and op.progress["expired-close:1"] == 4
        assert db.get(Showtime, 1).sales_state == "CLOSED"
        assert db.get(CinemaRoom, 1).operation_id is None


def test_bootstrap_retry_after_lost_open_ack_does_not_replay_older_close(cinema_store):
    from sqlalchemy import create_engine
    from cinema_service.migrate import bootstrap
    seed(cinema_store)
    schema='bootstrap_'+uuid4().hex
    with cinema_store.begin() as conn: conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    source=create_engine(cinema_store.url,connect_args={'options':f'-csearch_path={schema}'})
    with source.begin() as conn:
        conn.execute(text("CREATE TABLE domain_ownership(domain text,owner text); INSERT INTO domain_ownership VALUES ('cinema','maintenance')"))
        conn.execute(text("CREATE TABLE bookings(booking_status text,expires_at timestamptz,booking_date timestamptz,sales_version integer)"))
        conn.execute(text("CREATE TABLE seat_status(status text,hold_expired_at timestamptz,sales_version integer,hold_by_user_id integer)"))
    class LostOpen(Peer):
        def open(self,payload,epoch):
            super().open(payload,epoch)
            if len(self.opened)==1: raise RemoteFailure(503,"Lost open response")
    peer=LostOpen()
    try:
        with pytest.raises(ValueError): bootstrap(source,cinema_store,peer)
        assert bootstrap(source,cinema_store,peer)==1
        assert peer.closed==[(1,1)]
        assert len(peer.opened)==2 and peer.opened[0]==peer.opened[1]
        with Session(cinema_store) as db: assert db.get(Operation,'bootstrap-1').status=='DONE'
    finally:
        source.dispose()
        with cinema_store.begin() as conn: conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


def test_legacy_publication_with_catalog_binding_id_opens_and_installs_cleanly(cinema_store):
    import json as py_json
    from hashlib import sha256

    seed(cinema_store)
    with Session(cinema_store) as db:
        show = db.get(Showtime, 1)
        snap = service.snapshot(db, show, 1)
        normalized_digest = snap.digest()
        legacy_snapshot = {**snap.model_dump(mode="json"), "catalog_binding_id": "legacy-binding-1"}
        legacy_digest = sha256(
            py_json.dumps(legacy_snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()
        assert service.may_open(legacy_snapshot) is True
        db.add(
            Publication(
                showtime_id=1,
                sales_version=1,
                snapshot=legacy_snapshot,
                digest=legacy_digest,
                acknowledged=True,
            )
        )
        show.sales_version = 1
        db.commit()
        op_id = service.create_operation(db, "OPEN", {}, 1, 1, 91)

    open_requests = []
    import_requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = py_json.loads(request.content.decode()) if request.content else {}
        if request.url.path == "/internal/v1/sales/1/close":
            return httpx.Response(200, json={"epoch": body["epoch"], "is_open": False})
        if request.url.path == "/internal/v1/sales/1/open":
            open_requests.append(body)
            return httpx.Response(
                200,
                json={
                    "sales_version": body["sales_version"],
                    "is_open": True,
                    "digest": body["digest"],
                    "epoch": body["epoch"],
                },
            )
        if request.url.path == "/internal/v1/sales/1/import":
            import_requests.append(body)
            return httpx.Response(
                200,
                json={
                    "showtime_id": 1,
                    "acknowledged": True,
                    "digest": body["digest"],
                    "sales_version": 1,
                    "epoch": body["epoch"],
                },
            )
        return httpx.Response(404)

    settings = Settings(service_key="k" * 32)
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        clients = Clients(settings, http)
        service.execute(cinema_store, op_id, clients)
        clients.install(legacy_snapshot, 5)

    assert len(open_requests) == 1
    assert open_requests[0]["digest"] == legacy_digest
    assert len(import_requests) == 1
    assert "catalog_binding_id" not in import_requests[0]["snapshot"]
    assert import_requests[0]["digest"] == normalized_digest
    with Session(cinema_store) as db:
        op = db.get(Operation, op_id)
        assert (op.status, op.phase) == ("DONE", "DONE")
        assert db.get(CinemaRoom, 1).operation_id is None
        assert db.get(Showtime, 1).sales_state == "OPEN"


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
    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")
    with Session(cinema_store) as db:
        finalize_op = db.get(Operation, "op-finalize")
        assert (finalize_op.phase, finalize_op.status, finalize_op.retry_count, finalize_op.next_retry_at) == (
            "DONE",
            "DONE",
            0,
            None,
        )
        assert finalize_op.message == "Đã hoàn tất và xác nhận cấu hình bán vé"
        compensate_op = db.get(Operation, "op-compensate")
        assert (compensate_op.status, compensate_op.message, compensate_op.retry_count, compensate_op.next_retry_at) == (
            "FAILED",
            "Catalog failure",
            0,
            None,
        )
        assert db.get(CinemaRoom, 1).operation_id is None
        assert db.get(CinemaRoom, 2).operation_id is None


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
def test_malformed_catalog_batch_payload_defers_to_retry(cinema_store, bad_film):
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
        op_id = service.create_operation(db, "SHOW_CREATE", body, 1, None, 91)
    service.execute(cinema_store, op_id, MalformedPeer())
    with Session(cinema_store) as db:
        op = db.get(Operation, op_id)
        assert (op.status, op.phase, op.retry_count) == ("RETRY", "APPLYING", 1)
        assert db.get(CinemaRoom, 1).operation_id == op_id
