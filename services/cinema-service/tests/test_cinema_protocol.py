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
            catalog_binding_id=str(uuid4()),catalog_film_snapshot={"id":101,"title":"Independent film","catalog_version":1,"format_ids":[201],"format_name":"2D"}))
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
    def reference(self,*args): return {}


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


def test_terminal_bind_rejection_seals_operation_then_releases_reservation(cinema_store):
    seed(cinema_store)
    class Rejected(Peer):
        def catalog(self,*args,**kwargs): raise RemoteFailure(400,"Phim không còn hỗ trợ cấu hình")
        def reference(self,*args): self.released=args
    peer=Rejected()
    with Session(cinema_store) as db:
        body=dict(film_id=101,format_id=201,room_id=1,show_date=(date.today()+timedelta(days=6)).isoformat(),start_time="18:00",end_time="20:00")
        op_id=service.create_operation(db,"SHOW_CREATE",body,1,None,91)
    service.execute(cinema_store,op_id,peer)
    with Session(cinema_store) as db:
        op=db.get(Operation,op_id)
        assert (op.phase,op.status)==("COMPENSATING","RETRY")
        assert db.get(CinemaRoom,1).operation_id==op_id
        binding_id=op.progress['binding_id']
    service.execute(cinema_store,op_id,peer)
    assert peer.released==(binding_id,"release","cinema-operation:"+op_id)
    with Session(cinema_store) as db:
        assert db.get(Operation,op_id).status=="FAILED" and db.get(CinemaRoom,1).operation_id is None


def test_database_rejection_compensates_binding_without_retrying_mutation(cinema_store, monkeypatch):
    seed(cinema_store)
    clock = Clock(monkeypatch)

    class CatalogPeer(Peer):
        def __init__(self):
            super().__init__()
            self.binds = []
            self.releases = []
            self.fail_release = True

        def catalog(self, method, path, *, json):
            self.binds.append(json["id"])
            # The concurrent writer commits after Cinema's preflight check. The
            # database exclusion constraint must still reject Cinema's mutation.
            with Session(cinema_store) as db:
                db.add(Showtime(room_id=1, film_id=101, format_id=201,
                                show_date=date.fromisoformat(json["show_date"]),
                                start_time=__import__("datetime").time(18),
                                end_time=__import__("datetime").time(20)))
                db.commit()
            return {"id": json["id"], "film_snapshot": {"id": 101}}

        def reference(self, *command):
            self.releases.append(command)
            if self.fail_release:
                raise RemoteFailure(503, "Catalog unavailable")

    peer = CatalogPeer()
    with Session(cinema_store) as db:
        body = dict(film_id=101, format_id=201, room_id=1, show_date=(date.today() + timedelta(days=6)).isoformat(),
                    start_time="18:00", end_time="20:00")
        op_id = service.create_operation(db, "SHOW_CREATE", body, 1, None, 91)
    service.execute(cinema_store, op_id, peer)
    with Session(cinema_store) as db:
        op = db.get(Operation, op_id)
        binding_id = op.progress["binding_id"]
        assert (op.status, op.phase, op.retry_count) == ("RETRY", "COMPENSATING", 0)
        assert len(db.scalars(select(Showtime)).all()) == 2
        assert db.scalars(select(Publication)).all() == []
    for delay in (2, 4, 8, 16, 32):
        service.execute(cinema_store, op_id, peer)
        clock.advance(delay)
    service.execute(cinema_store, op_id, peer)
    with Session(cinema_store) as db:
        op = db.get(Operation, op_id, with_for_update=True)
        assert (op.status, op.phase) == ("NEEDS_ATTENTION", "COMPENSATING")
        assert db.get(CinemaRoom, 1).operation_id is None
        owner_id = service.create_operation(db, "CLOSE", {}, 1, 1, 92)
        service.requeue_operation(db, op)
        db.commit()
    peer.fail_release = False
    service.execute(cinema_store, op_id, peer)
    with Session(cinema_store) as db:
        assert db.get(Operation, op_id).status == "FAILED"
        assert db.get(CinemaRoom, 1).operation_id == owner_id
    assert peer.binds == [binding_id]
    assert peer.releases == [(binding_id, "release", "cinema-operation:" + op_id)] * 7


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
