from datetime import date, time, timedelta
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
import time as wall
from uuid import uuid4
import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select, text, inspect
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session
from booking_service.config import Settings, settings
from booking_service.models import Booking, SeatStatus, Ticket
from booking_service.legacy_sales import SalesSnapshot
from booking_service.schemas.booking import BookingCreateRequest
from booking_service import reservations, bookings, sales
from booking_service.main import create_app
from booking_service.worker import tick
from cinema_platform.events import OutboxRecord
from booking_service.checkout import require_checkout
from booking_service import payment_saga
from test_four_table_runtime import capture


@pytest.fixture
def ready(booking_store, monkeypatch):
    item = SalesSnapshot(
        showtime_id=1, sales_version=1, film_id=2000001, format_id=2000002,
        film=dict(id=2000001, title="Only in Catalog", catalog_version=1, format_ids=[2000002], format_name="2D"),
        room=dict(id=2000003, theater_id=2000004, name="Only in Cinema", capacity=10, status="ACTIVE"),
        theater=dict(id=2000004, name="Independent theater", address="Test", city="Test"),
        show_date=date.today() + timedelta(days=5), start_time=time(18), end_time=time(20),
        status="ACTIVE", seat_count=2,
        seats=[dict(id=i, seat_name=f"A{i}", seat_type_id=100, seat_type="Standard", price="75000.00", status="ACTIVE") for i in [1, 2]],
    )
    wire=item.model_dump(mode='json'); wire.pop('sales_version'); wire['is_open']=True
    def cinema_read(path,**params):
        if path=='': return dict(items=[wire],has_more=False,next_offset=None)
        if path != '/1': raise HTTPException(409,'Unknown showtime')
        return wire
    monkeypatch.setattr(sales,'_read',cinema_read)
    monkeypatch.setattr("booking_service.bookings.contact", lambda uid: SimpleNamespace(full_name="Test", email="test@example.test", phone=None))
    return booking_store


def request(user=1, ids=(1, 2), total=150000):
    return BookingCreateRequest(
        userId=user, showtimeId=1, totalAmount=total, paymentMethod="Online",
        seats=[dict(seat_id=i, price=.01) for i in ids],
    )


def test_api_auth_hold_checkout_retry_and_signed_return_keep_contract(ready):
    state=dict(user_id=1,role='USER',is_active=True,permissions=[])
    app=create_app(Settings(writes_enabled=True),engine=ready,auth_transport=httpx.MockTransport(lambda _:httpx.Response(200,json=state)))
    headers={'Authorization':'Bearer test'}
    with TestClient(app) as client:
        assert client.get('/health/ready').status_code==200
        assert client.post('/seats/hold',json=dict(showtime_id=1,seat_ids=[1])).status_code==401
        assert client.post('/seats/hold',headers=headers,json=dict(showtime_id=1,seat_ids=[1,2])).status_code==200
        created=client.post('/bookings',headers={**headers,'Idempotency-Key':'api'},json=request().model_dump(mode='json'))
        assert created.status_code==201,created.text
        bid=created.json()['bookingId']
        assert client.post('/bookings',headers={**headers,'Idempotency-Key':'api'},json=request().model_dump(mode='json')).json()==created.json()
        assert client.get(f'/tickets/booking/{bid}',headers=headers).json()==[]
        assert client.get('/payment/vnpay-ipn').status_code==404
        with Session(ready) as db:
            payment_saga.receive(db,capture(bid,require_checkout(db,db.get(Booking,bid)))); db.commit()
        tickets=client.get(f'/tickets/booking/{bid}',headers=headers).json()
        assert len(tickets)==2
        path='/tickets/'+tickets[0]['ticket_code']+'/check-in'
        assert client.post(path,headers=headers).status_code==403
        state['permissions']=['tickets.check_in']
        assert client.post(path,headers=headers).status_code==200
        assert client.post(path,headers=headers).status_code==409
        state['user_id']=2
        assert client.get(f'/bookings/{bid}',headers=headers).status_code==403



def test_exact_seat_hold_rejects_a_different_selection(ready):
    state = dict(user_id=1, role="USER", is_active=True, permissions=[])
    cfg = Settings(writes_enabled=True, redis_url=settings.redis_url, hash_secret="isolated-custom-merchant-key-32-characters")
    app = create_app(cfg, engine=ready, auth_transport=httpx.MockTransport(lambda r: httpx.Response(200, json=state)))
    headers = {"Authorization": "Bearer isolated-token"}
    body = dict(showtime_id=1, seat_ids=[1], require_exact_selection=True)
    with TestClient(app) as client:
        first = client.post("/seats/hold", headers=headers, json=body)
        assert first.status_code == 200, first.text
        retry = client.post("/seats/hold", headers=headers, json=body)
        assert retry.status_code == 200 and retry.json() == first.json()
        different = client.post("/seats/hold", headers=headers, json={**body, "seat_ids": [2]})
        assert different.status_code == 409, different.text
        seats = client.get("/seats/showtime/1", headers=headers).json()
        assert [seat["seat_id"] for seat in seats if seat["is_held_by_me"]] == [1]


def test_atomic_multi_seat_hold_with_reverse_order_has_one_winner(ready):
    barrier = Barrier(2)

    def writer(user):
        with Session(ready) as db:
            barrier.wait(timeout=10)
            try:
                reservations.hold(db, 1, [2, 1] if user == 1 else [1, 2], user)
                return 200
            except HTTPException as exc:
                db.rollback()
                return exc.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(writer, [1, 2])) == [200, 409]
    holds = reservations.showtime_holds(1, [1, 2])
    assert set(holds) == {1, 2}
    assert len({owner for owner, _, _ in holds.values()}) == 1


@pytest.mark.parametrize("same_key", [True, False])
def test_checkout_race_never_creates_two_orders_for_one_hold(ready, same_key):
    with Session(ready) as db:
        reservations.hold(db, 1, [1, 2], 1)
    barrier = Barrier(2)

    def writer(index):
        with Session(ready) as db:
            barrier.wait(timeout=10)
            try:
                return bookings.create(db, request(), 1, "same" if same_key else f"key-{index}")["bookingId"]
            except HTTPException as exc:
                db.rollback()
                return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        result = list(pool.map(writer, [1, 2]))
    if same_key:
        assert result[0] == result[1]
    else:
        assert result.count("rejected") == 1
    with Session(ready) as db:
        assert len(list(db.scalars(select(Booking)))) == 1


def test_checkout_and_deadline_are_immutable_and_failed_multi_seat_hold_leaves_no_partial_hold(ready):
    with Session(ready) as db:
        reservations.hold(db, 1, [1], 2)
    with Session(ready) as db:
        with pytest.raises(HTTPException):
            reservations.hold(db, 1, [2, 1], 1)
        assert reservations.showtime_holds(1, [1, 2]).keys() == {1}
        assert reservations.showtime_holds(1, [1])[1][0] == 2
        reservations.release(db, 1, [1], 2)
        reservations.hold(db, 1, [1, 2], 1)
        bookings.create(db, request(), 1, "immutable")
    for query in [
        "UPDATE bookings SET checkout_digest=repeat('f',64)",
        "UPDATE bookings SET expires_at=expires_at+interval '1 minute'",
        "UPDATE bookings SET total_amount=1",
        "UPDATE tickets SET price=1",
    ]:
        with pytest.raises(DBAPIError):
            with ready.begin() as conn:
                conn.execute(text(query))


def test_expiry_and_late_payment_are_serialized_and_cannot_consume_new_hold(ready, monkeypatch):
    monkeypatch.setattr(settings, "hold_seconds", 2)
    with Session(ready) as db:
        first_exp = reservations.hold(db, 1, [1, 2], 1)[0]["hold_expired_at"]
        result = bookings.create(db, request(), 1, "expires")
        booking = db.get(Booking, result["bookingId"])
        payload = capture(booking.id,require_checkout(db,booking))
        bid = booking.id
        db.commit()
    wall.sleep(2.1)
    barrier = Barrier(2)

    def run(index):
        barrier.wait(timeout=10)
        if index == 0:
            return tick(ready)
        with Session(ready) as db:
            result=payment_saga.receive(db,payload); db.commit(); return result

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(run, [0, 1]))
    with Session(ready) as db:
        assert db.get(Booking, bid).booking_status == "EXPIRED"
        assert db.get(Booking,bid).payment_status == "PAID"
        assert all(t.status == "CANCELLED" for t in db.scalars(select(Ticket)))
        new_exp = reservations.hold(db, 1, [1, 2], 1)[0]["hold_expired_at"]
        assert new_exp != first_exp
        payment_saga.receive(db,payload); db.commit()
        holds = reservations.showtime_holds(1, [1, 2])
        assert set(holds) == {1, 2} and all(exp == new_exp for _, _, exp in holds.values())
        assert db.scalar(select(SeatStatus)) is None


def test_redis_unavailable_fails_closed_503(ready, monkeypatch):
    state = dict(user_id=1, role="USER", is_active=True, permissions=[])
    cfg = Settings(writes_enabled=True, redis_url="redis://127.0.0.1:1/0", hash_secret="isolated-custom-merchant-key-32-characters")
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:1/0")
    reservations._REDIS_CLIENTS.clear()
    app = create_app(cfg, engine=ready, auth_transport=httpx.MockTransport(lambda r: httpx.Response(200, json=state)))
    headers = {"Authorization": "Bearer isolated-token"}
    with TestClient(app) as client:
        assert client.get("/health/ready").status_code == 503
        assert client.post("/seats/hold", headers=headers, json=dict(showtime_id=1, seat_ids=[1])).status_code == 503
        assert client.post("/bookings", headers={**headers, "Idempotency-Key": "down-1"}, json=request().model_dump(mode="json")).status_code == 503


def test_optimistic_lock_prevents_double_booking(ready):
    with Session(ready) as db:
        db.add(SeatStatus(showtime_id=1, seat_id=1, status="AVAILABLE", version=3))
        db.commit()
    with Session(ready) as db1, Session(ready) as db2:
        row1 = db1.scalar(select(SeatStatus).where(SeatStatus.showtime_id == 1, SeatStatus.seat_id == 1))
        row2 = db2.scalar(select(SeatStatus).where(SeatStatus.showtime_id == 1, SeatStatus.seat_id == 1))
        assert row1.version == row2.version == 3
        assert reservations.book_seats_optimistic(db1, 1, [1]) is True
        db1.commit()
        assert reservations.book_seats_optimistic(db2, 1, [1]) is False
        db2.rollback()
    with Session(ready) as db:
        final = db.scalar(select(SeatStatus).where(SeatStatus.showtime_id == 1, SeatStatus.seat_id == 1))
        assert (final.status, final.version) == ("BOOKED", 4)


def test_store_has_no_external_domain_tables_or_imports(ready):
    from pathlib import Path
    for path in (Path(__file__).resolve().parents[1] / "src").rglob("*.py"):
        content = path.read_text()
        assert "from app." not in content and "import app." not in content
    with ready.connect() as conn:
        schema = conn.exec_driver_sql("select current_schema()").scalar_one()
    names = set(inspect(ready).get_table_names(schema=schema))
    assert not names & {"users", "films", "showtimes", "seats", "theaters", "reviews", "ai_conversations", "reservations", "booking_sales_gates"}
    seat_cols = {col["name"] for col in inspect(ready).get_columns("seat_status", schema=schema)}
    assert seat_cols == {"id", "seat_id", "showtime_id", "status", "version", "created_at", "updated_at"}


def test_failure_after_provider_validation_preserves_paid_evidence_and_retries_once(ready,monkeypatch):
    with Session(ready) as db:
        reservations.hold(db,1,[1,2],1)
        bid=bookings.create(db,request(),1,'failure')['bookingId']
        event=capture(bid,require_checkout(db,db.get(Booking,bid)))
    from booking_service.tickets import TicketService
    original=TicketService.issue_for_booking
    monkeypatch.setattr(TicketService,'issue_for_booking',lambda *args:(_ for _ in ()).throw(RuntimeError('Injected ticket failure')))
    with Session(ready) as db,pytest.raises(RuntimeError): payment_saga.receive(db,event)
    with Session(ready) as db:
        assert db.get(Booking,bid).payment_status=='PENDING'
        assert all(t.status=='PENDING' for t in db.scalars(select(Ticket)))
    monkeypatch.setattr(TicketService,'issue_for_booking',original)
    with Session(ready) as db:
        payment_saga.receive(db,event); db.commit()
        payment_saga.receive(db,event); db.commit()
        assert len(list(db.scalars(select(Ticket).where(Ticket.status=='ISSUED'))))==2



def test_showtime_facts_apply_start_time_before_limit(booking_store,monkeypatch):
    day=date.today()+timedelta(days=3)
    from cinema_platform.sales_contracts import SalesRead
    from booking_service import facts
    shows=[]
    for identifier,start,is_open in [(1,time(21),True),(2,time(20,15),True),(3,time(20,10),False),*[(i,time(19,30),True) for i in range(10,31)]]:
        shows.append(SalesRead(showtime_id=identifier,film_id=1,format_id=1,
            film=dict(id=1,title='Film',catalog_version=1,format_ids=[1],format_name='2D'),
            room=dict(id=identifier,theater_id=2,name='Room',capacity=1,status='ACTIVE'),
            theater=dict(id=2,name='Cinema',address='Test',city='Test'),show_date=day,start_time=start,end_time=time(23),
            status='ACTIVE',is_open=is_open,seat_count=1,seats=[dict(id=1,seat_name='A1',seat_type_id=1,seat_type='Standard',price='75000',status='ACTIVE')]))
    def future(*args,**kwargs):
        cutoff=kwargs.get('start_after')
        return iter(sorted((show for show in shows if show.is_open and (cutoff is None or show.start_time>=cutoff)),key=lambda show:(show.start_time,show.id)))
    monkeypatch.setattr(facts,'future_configs',future)

    from cinema_platform.auth import hash_service_key

    ai_key = "a" * 32
    payment_key = "p" * 32
    app = create_app(
        Settings(
            service_key="b" * 32,
            redis_url=settings.redis_url,
            caller_key_hashes={
                "ai": hash_service_key(ai_key),
                "payment": hash_service_key(payment_key),
            },
        ),
        engine=booking_store,
    )
    payload = {"call": {"name": "get_showtimes", "context": {"film_id": 1, "theater_id": 2, "show_date": day.isoformat()}}}
    headers = {"X-Service-Key": ai_key}
    path = "/internal/v1/booking-read/tool"
    with TestClient(app) as client:
        response = client.post(path, json=payload, headers=headers)
        assert response.status_code == 200, response.text
        assert [row["id"] for row in response.json()] == [f"showtime:{identifier}" for identifier in range(10, 30)]

        assert client.get("/internal/v1/payment-results/1", headers=headers).status_code == 403
        assert client.get("/internal/v1/checkouts/1", headers=headers).status_code == 403
        assert client.get("/internal/v1/sales/1/state", headers=headers).status_code == 403
        assert client.post(path, json=payload, headers={"X-Service-Key": payment_key}).status_code == 403
        assert client.get("/internal/v1/payment-results/1", headers={"X-Service-Key": payment_key}).status_code == 404

        for start_after in ("20:00:00", "20:15:00"):
            payload["call"]["context"]["start_after"] = start_after
            response = client.post(path, json=payload, headers=headers)
            assert response.status_code == 200, response.text
            assert [row["id"] for row in response.json()] == ["showtime:2", "showtime:1"]

        for invalid in ("invalid", "20:00:00+07:00"):
            payload["call"]["context"]["start_after"] = invalid
            assert client.post(path, json=payload, headers=headers).status_code == 422


@pytest.mark.parametrize("booking_store", ["booking_007"], indirect=True)
def test_upgrade_booking_007_to_008_preserves_bookings_tickets_prices_and_schema(booking_store):
    import json
    from datetime import datetime, timezone
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from cinema_platform import reporting

    stamp = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
    used_at = datetime(2026, 11, 20, 12, 30, tzinfo=timezone.utc)
    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    pub = SalesSnapshot(
        showtime_id=1, sales_version=1, film_id=101, format_id=201,
        film=dict(id=101, title="Upgrade Film", catalog_version=1, format_ids=[201], format_name="2D"),
        room=dict(id=301, theater_id=401, name="Room 1", capacity=10, status="ACTIVE"),
        theater=dict(id=401, name="Theater 1", address="Addr", city="City"),
        show_date=date.today() + timedelta(days=5), start_time=time(18), end_time=time(20),
        status="ACTIVE", seat_count=5,
        seats=[dict(id=i, seat_name=f"A{i}", seat_type_id=501, seat_type="Standard",
                    price=f"{70000 + i * 5000}.00", status="ACTIVE") for i in range(1, 6)],
    )

    with booking_store.begin() as conn:
        conn.execute(text("""
            INSERT INTO booking_sales_configurations(
                showtime_id, sales_version, digest, film_id, room_id, theater_id,
                show_date, start_time, end_time, status, snapshot, imported_at
            ) VALUES (
                1, 1, :digest, 101, 301, 401,
                :show_date, :start_time, :end_time, 'ACTIVE', CAST(:snapshot AS jsonb), :stamp
            )
        """), {
            "digest": pub.digest(),
            "show_date": pub.show_date,
            "start_time": pub.start_time,
            "end_time": pub.end_time,
            "snapshot": json.dumps(pub.model_dump(mode="json")),
            "stamp": stamp,
        })
        conn.execute(text("""
            INSERT INTO booking_sales_gates(showtime_id, sales_version, epoch, action, is_open)
            VALUES (1, 1, 3, 'OPEN', true)
        """))
        for tbl in ("reservations", "bookings", "tickets", "seat_status", "booking_payment_receipts"):
            conn.execute(text(f"ALTER TABLE {tbl} DISABLE TRIGGER USER"))
        conn.execute(text("""
            INSERT INTO reservations(id,user_id,showtime_id,sales_version,seat_ids,status,expires_at,created_at) VALUES
              ('res-paid',1,1,1,'[1,2]','CONFIRMED',:future,:stamp),
              ('res-pend',2,1,1,'[3,4]','CHECKOUT',:future,:stamp),
              ('res-canc',3,1,1,'[5]','RELEASED',:future,:stamp)
        """), {"future": future, "stamp": stamp})
        conn.execute(text("""
            INSERT INTO bookings(id,user_id,showtime_id,sales_version,catalog_film_snapshot,booking_date,
                total_amount,payment_method,payment_status,booking_status,created_at,expires_at,
                reservation_id,booking_version,currency) VALUES
              (1,1,1,1,'{"title":"Upgrade Film"}',:stamp,155000.00,'VNPAY','PAID','CONFIRMED',:stamp,:future,'res-paid',1,'VND'),
              (2,2,1,1,'{"title":"Upgrade Film"}',:stamp,175000.00,'VNPAY','PENDING','PENDING',:stamp,:future,'res-pend',1,'VND'),
              (3,3,1,1,'{"title":"Upgrade Film"}',:stamp,95000.00,'VNPAY','CANCELLED','CANCELLED',:stamp,:future,'res-canc',1,'VND')
        """), {"future": future, "stamp": stamp})
        conn.execute(text("""
            INSERT INTO seat_status(seat_id,showtime_id,status,version,hold_by_user_id,hold_expired_at,
                created_at,updated_at,sales_version,reservation_id) VALUES
              (1,1,'BOOKED',2,NULL,NULL,:stamp,:stamp,1,'res-paid'),
              (2,1,'BOOKED',2,NULL,NULL,:stamp,:stamp,1,'res-paid'),
              (3,1,'HOLD',1,2,:future,:stamp,:stamp,1,'res-pend'),
              (4,1,'HOLD',1,2,:future,:stamp,:stamp,1,'res-pend'),
              (5,1,'AVAILABLE',2,NULL,NULL,:stamp,:stamp,1,'res-canc')
        """), {"future": future, "stamp": stamp})
        conn.execute(text("""
            INSERT INTO tickets(id,booking_id,seat_id,price,ticket_code,status,issued_at,used_at) VALUES
              (101,1,1,75000.00,'HIST-CODE-1','ISSUED',:stamp,NULL),
              (102,1,2,80000.00,'HIST-CODE-2','USED',:stamp,:used_at),
              (103,2,3,85000.00,NULL,'PENDING',NULL,NULL),
              (104,2,4,90000.00,NULL,'PENDING',NULL,NULL),
              (105,3,5,95000.00,NULL,'CANCELLED',NULL,NULL)
        """), {"stamp": stamp, "used_at": used_at})
        conn.execute(text("""
            INSERT INTO checkout_snapshots(booking_id,booking_version,reservation_id,amount,currency,deadline,digest,snapshot)
            VALUES (1,1,'res-paid',155000.00,'VND',:future,:dig,CAST(:snapshot AS jsonb))
        """), {"future": future, "dig": "b" * 64, "snapshot": '{"booking_id":1}'})
        conn.execute(text("""
            INSERT INTO booking_payment_receipts(payment_id,booking_id,booking_version,amount,outcome,reason,result,created_at)
            VALUES (1,1,1,155000.00,'CONFIRMED','TICKETS_ISSUED',CAST(:result AS jsonb),:stamp)
        """), {
            "result": '{"payment_id":1,"booking_id":1,"booking_version":1,"reservation_id":"res-paid","checkout_digest":"bbbb","outcome":"CONFIRMED","reason":"TICKETS_ISSUED"}',
            "stamp": stamp,
        })
        for tbl in ("reservations", "bookings", "tickets", "seat_status", "booking_payment_receipts"):
            conn.execute(text(f"ALTER TABLE {tbl} ENABLE TRIGGER USER"))

    assert reporting.materialize(booking_store, "booking") > 0
    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "booking_008")

    inspector = inspect(booking_store)
    assert not inspector.has_table("reservations")
    assert not inspector.has_table("booking_sales_gates")
    seat_cols = [c["name"] for c in inspector.get_columns("seat_status")]
    assert set(seat_cols) == {"id", "seat_id", "showtime_id", "status", "version", "sales_version", "created_at", "updated_at"}
    assert "reservation_id" not in {c["name"] for c in inspector.get_columns("bookings")}
    assert "reservation_id" not in {c["name"] for c in inspector.get_columns("checkout_snapshots")}

    with Session(booking_store) as db:
        cfg_row = db.execute(text("SELECT * FROM booking_sales_configurations WHERE showtime_id=1 AND sales_version=1")).mappings().one()
        assert (cfg_row['is_current'], cfg_row['is_open'], cfg_row['epoch'], cfg_row['action']) == (True, True, 3, "OPEN")
        assert {s.seat_id: s.status for s in db.scalars(select(SeatStatus))} == {
            1: "BOOKED", 2: "BOOKED", 3: "AVAILABLE", 4: "AVAILABLE", 5: "AVAILABLE"
        }
        assert len(list(db.scalars(select(Ticket.id)))) == 5
        assert db.execute(text("SELECT digest FROM checkout_snapshots WHERE booking_id=1")).scalar_one() == "b" * 64

    with booking_store.connect() as conn:
        receipt = conn.execute(text("SELECT result FROM booking_payment_receipts WHERE payment_id=1")).scalar_one()
        assert "reservation_id" not in receipt
        assert not conn.execute(text("SELECT 1 FROM reporting_export WHERE kind='gate'")).all()
        cfg_export = conn.execute(text("SELECT payload FROM reporting_export WHERE kind='config'")).scalar_one()
        assert cfg_export["is_current"] is True

    reporting.materialize(booking_store, "booking")
    with booking_store.connect() as conn:
        assert conn.execute(text("SELECT deleted FROM report_source_facts WHERE kind='gate' AND key='1'")).scalar_one() is True


def test_create_booking_ticket_line_boundaries(booking_store, monkeypatch):
    monkeypatch.setattr(bookings,'contact',lambda uid:SimpleNamespace(full_name='Test',email='test@example.test',phone=None))
    pub = SalesSnapshot(
        showtime_id=1, sales_version=1, film_id=2000001, format_id=2000002,
        film=dict(id=2000001, title="Boundary Film", catalog_version=1, format_ids=[2000002], format_name="2D"),
        room=dict(id=2000003, theater_id=2000004, name="Big Room", capacity=25, status="ACTIVE"),
        theater=dict(id=2000004, name="Boundary Theater", address="Test", city="Test"),
        show_date=date.today() + timedelta(days=5), start_time=time(18), end_time=time(20),
        status="ACTIVE", seat_count=22,
        seats=[dict(id=i, seat_name=f"A{i}", seat_type_id=100, seat_type="Standard", price="50000.00", status="ACTIVE")
               for i in range(1, 23)],
    )
    wire=pub.model_dump(mode='json'); wire.pop('sales_version'); wire['is_open']=True
    def read(path,**kwargs):
        if path!='/1': raise HTTPException(409,'Unknown showtime')
        return wire
    monkeypatch.setattr(sales,'_read',read)

    state = dict(user_id=1, role="USER", is_active=True, permissions=[])
    app = create_app(
        Settings(writes_enabled=True, redis_url=settings.redis_url, hash_secret="isolated-custom-merchant-key-32-characters"),
        engine=booking_store,
        auth_transport=httpx.MockTransport(lambda _: httpx.Response(200, json=state)),
    )
    headers = {"Authorization": "Bearer isolated-token"}

    def body(seats, *, user_id=1, showtime_id=1):
        total = max(len(seats), 1) * 50000
        return dict(
            userId=user_id, showtimeId=showtime_id, totalAmount=total, paymentMethod="Online",
            seats=[dict(seat_id=s, price=50000) for s in seats],
        )

    with TestClient(app) as client:
        assert client.post("/bookings", headers=headers, json=body([])).status_code == 422
        assert client.post("/bookings", headers=headers, json=body(list(range(1, 22)))).status_code == 400
        assert client.post("/bookings", headers=headers, json=body([1, 1])).status_code == 400
        assert client.post("/bookings", headers=headers, json=body([1], user_id=99)).status_code == 403
        assert client.post("/bookings", headers=headers, json=body([1], showtime_id=999)).status_code == 409

        hold1 = client.post("/seats/hold", headers=headers, json=dict(showtime_id=1, seat_ids=[1]))
        assert hold1.status_code == 200, hold1.text
        created1 = client.post("/bookings", headers={**headers, "Idempotency-Key": "boundary-1"}, json=body([1]))
        assert created1.status_code == 201, created1.text
        bid1 = created1.json()["bookingId"]
        assert client.get(f"/tickets/booking/{bid1}", headers=headers).json() == []

        state["user_id"] = 2
        seats20 = list(range(2, 22))
        hold20 = client.post("/seats/hold", headers=headers, json=dict(showtime_id=1, seat_ids=seats20))
        assert hold20.status_code == 200, hold20.text
        created20 = client.post("/bookings", headers={**headers, "Idempotency-Key": "boundary-20"}, json=body(seats20, user_id=2))
        assert created20.status_code == 201, created20.text
        bid20 = created20.json()["bookingId"]
        assert client.get(f"/tickets/booking/{bid20}", headers=headers).json() == []

    with Session(booking_store) as db:
        t1 = list(db.scalars(select(Ticket).where(Ticket.booking_id == bid1)))
        t20 = list(db.scalars(select(Ticket).where(Ticket.booking_id == bid20)))
        assert len(t1) == 1 and all(t.status == "PENDING" and t.ticket_code is None for t in t1)
        assert len(t20) == 20 and all(t.status == "PENDING" and t.ticket_code is None for t in t20)


def test_release_respects_expected_hold_expiry(ready, monkeypatch):
    t0 = reservations.now()
    monkeypatch.setattr(reservations, "now", lambda: t0)
    with Session(ready) as db:
        first = reservations.hold(db, 1, [1], 1)
        old_exp = first[0]["hold_expired_at"]
        assert reservations.release(db, 1, [1], 1, expected_expires_at=old_exp) == 1

    t1 = t0 + timedelta(seconds=5)
    monkeypatch.setattr(reservations, "now", lambda: t1)
    with Session(ready) as db:
        second = reservations.hold(db, 1, [1], 1)
        new_exp = second[0]["hold_expired_at"]
        assert new_exp > old_exp
        # Stale release carrying the previous hold's expiry leaves the newer hold intact.
        assert reservations.release(db, 1, [1], 1, expected_expires_at=old_exp) == 0
        assert reservations.count_live_holds(1) == 1
        assert reservations.release(db, 1, [1], 1, expected_expires_at=new_exp) == 1
        assert reservations.count_live_holds(1) == 0
