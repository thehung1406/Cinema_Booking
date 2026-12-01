from datetime import date,time,timedelta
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
from sqlalchemy import select,text,event
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session
from booking_service.config import Settings,settings
from booking_service.models import Model,SalesBase,Booking,Reservation,Checkout,Idempotency,SeatStatus,Payment,Ticket
from booking_service.models.sales import SalesConfiguration, SalesGate
from booking_service.schemas.sales import SalesSnapshot
from booking_service.schemas.booking import BookingCreateRequest
from booking_service import reservations,bookings,sales
from booking_service.main import create_app
from booking_service.payments import PaymentService
from booking_service.payment_repo import PaymentRepository
from booking_service.worker import tick
from cinema_platform.events import OutboxRecord


@pytest.fixture
def ready(booking_store,monkeypatch):
    item=SalesSnapshot(showtime_id=1,sales_version=1,catalog_binding_id=uuid4(),film_id=2000001,format_id=2000002,
        film=dict(id=2000001,title='Only in Catalog',catalog_version=1,format_ids=[2000002],format_name='2D'),
        room=dict(id=2000003,theater_id=2000004,name='Only in Cinema',capacity=10,status='ACTIVE'),
        theater=dict(id=2000004,name='Independent theater',address='Test',city='Test'),show_date=date.today()+timedelta(days=5),start_time=time(18),end_time=time(20),status='ACTIVE',seat_count=2,
        seats=[dict(id=i,seat_name=f'A{i}',seat_type_id=100,seat_type='Standard',price='75000.00',status='ACTIVE') for i in [1,2]])
    with Session(booking_store) as db:
        sales.close(db,1,1); sales.install(db,item,item.digest(),2); sales.open_sales(db,1,1,item.digest(),3)
    monkeypatch.setattr('booking_service.bookings.contact',lambda uid:SimpleNamespace(full_name='Test',email='test@example.test',phone=None))
    return booking_store


def request(user=1,ids=(1,2),reservation=None,total=150000):
    return BookingCreateRequest(userId=user,showtimeId=1,totalAmount=total,paymentMethod='Online',reservationId=reservation,seats=[dict(seat_id=i,price=.01) for i in ids])

def params(payment):
    return dict(vnp_TxnRef=payment.merchant_ref,vnp_TmnCode=settings.tmn_code,vnp_Amount=str(int(payment.amount*100)),vnp_ResponseCode='00',vnp_TransactionStatus='00',vnp_TransactionNo=uuid4().hex)


def test_api_auth_reservation_checkout_retry_and_signed_return_keep_contract(ready):
    state=dict(user_id=1,role='USER',is_active=True,permissions=[])
    cfg=Settings(writes_enabled=True,hash_secret='isolated-custom-merchant-key-32-characters')
    app=create_app(cfg,engine=ready,auth_transport=httpx.MockTransport(lambda r:httpx.Response(200,json=state)))
    headers={'Authorization':'Bearer isolated-token'}
    with TestClient(app) as client:
        assert client.post('/seats/hold',json=dict(showtime_id=1,seat_ids=[1])).status_code==401
        first=client.post('/seats/hold',headers=headers,json=dict(showtime_id=1,seat_ids=[1])); assert first.status_code==200,first.text
        rid=first.json()[0]['reservation_id']; deadline=first.json()[0]['hold_expired_at']
        second=client.post('/seats/hold',headers=headers,json=dict(showtime_id=1,seat_ids=[2],reservation_id=rid))
        assert second.json()[0]['reservation_id']==rid and second.json()[0]['hold_expired_at']==deadline
        assert all(s['reservation_id'] is None for s in client.get('/seats/showtime/1').json())
        body=request(reservation=rid).model_dump(mode='json')
        response=client.post('/bookings',headers={**headers,'Idempotency-Key':'checkout-1'},json=body)
        assert response.status_code==201,response.text
        bid=response.json()['bookingId']
        assert client.get(f'/tickets/booking/{bid}',headers=headers).json()==[]
        assert client.post('/bookings',headers={**headers,'Idempotency-Key':'checkout-1'},json=body).json()==response.json()
        assert client.post('/bookings',headers={**headers,'Idempotency-Key':'checkout-1'},json={**body,'totalAmount':'1.00'}).status_code==409
        assert client.post('/seats/release',headers=headers,json=dict(showtime_id=1,seat_ids=[1],reservation_id=rid)).status_code==409
        url=client.post('/payment/vnpay-url',headers=headers,json=dict(bookingId=bid)); assert url.status_code==200,url.text
        assert client.post('/payment/vnpay-url',headers=headers,json=dict(bookingId=bid)).json()==url.json()
        with Session(ready) as db: payment=db.scalar(select(Payment).where(Payment.booking_id==bid)); payload=params(payment)
        import hashlib,hmac,urllib.parse
        encoded='&'.join(f'{k}={urllib.parse.quote_plus(str(v))}' for k,v in sorted(payload.items()))
        payload['vnp_SecureHash']=hmac.new(cfg.hash_secret.encode(),encoded.encode(),hashlib.sha512).hexdigest()
        result=client.get('/payment/vnpay-ipn',params=payload)
        assert result.json()['RspCode']=='00',result.text
        assert client.get('/payment/vnpay-ipn',params=payload).json()['RspCode']=='02'
        tickets=client.get(f'/tickets/booking/{bid}',headers=headers).json(); assert len(tickets)==2
        assert all('booking_detail_id' not in t for t in tickets)
        assert client.post('/tickets/'+tickets[0]['ticket_code']+'/check-in',headers=headers).status_code==403
        state['permissions']=['tickets.check_in']
        assert client.post('/tickets/'+tickets[0]['ticket_code']+'/check-in',headers=headers).status_code==200
        assert client.post('/tickets/'+tickets[0]['ticket_code']+'/check-in',headers=headers).status_code==409
        state['user_id']=2
        assert client.get(f'/bookings/{bid}',headers=headers).status_code==403
    with Session(ready) as db:
        assert len(list(db.scalars(select(Booking))))==1
        assert len(list(db.scalars(select(OutboxRecord))))==3
        checkout=db.get(Checkout,bid)
        assert checkout.amount==150000 and checkout.currency=='VND' and checkout.snapshot['seats'][0]['price']=='75000.00'


def test_exact_seat_hold_rejects_a_different_selection(ready):
    state=dict(user_id=1,role='USER',is_active=True,permissions=[])
    cfg=Settings(writes_enabled=True,hash_secret='isolated-custom-merchant-key-32-characters')
    app=create_app(cfg,engine=ready,auth_transport=httpx.MockTransport(lambda r:httpx.Response(200,json=state)))
    headers={'Authorization':'Bearer isolated-token'}
    body=dict(showtime_id=1,seat_ids=[1],require_exact_selection=True)
    with TestClient(app) as client:
        first=client.post('/seats/hold',headers=headers,json=body)
        assert first.status_code==200,first.text
        retry=client.post('/seats/hold',headers=headers,json=body)
        assert retry.status_code==200 and retry.json()==first.json()
        different=client.post('/seats/hold',headers=headers,json={**body,'seat_ids':[2]})
        assert different.status_code==409,different.text
        seats=client.get('/seats/showtime/1',headers=headers).json()
        assert [seat['seat_id'] for seat in seats if seat['is_held_by_me']]==[1]


def test_atomic_multi_seat_hold_with_reverse_order_has_one_winner(ready):
    barrier=Barrier(2)
    def writer(user):
        with Session(ready) as db:
            barrier.wait(timeout=10)
            try: reservations.hold(db,1,[2,1] if user==1 else [1,2],user); return 200
            except HTTPException as exc: db.rollback(); return exc.status_code
    with ThreadPoolExecutor(max_workers=2) as pool: assert sorted(pool.map(writer,[1,2]))==[200,409]
    with Session(ready) as db:
        held=list(db.scalars(select(SeatStatus)))
        assert len(held)==2 and len({s.reservation_id for s in held})==1 and len({s.hold_by_user_id for s in held})==1


@pytest.mark.parametrize('same_key',[True,False])
def test_checkout_race_never_creates_two_orders_for_one_reservation(ready,same_key):
    with Session(ready) as db: rid=reservations.hold(db,1,[1,2],1)[0]['reservation_id']
    barrier=Barrier(2)
    def writer(index):
        with Session(ready) as db:
            barrier.wait(timeout=10)
            try: return bookings.create(db,request(reservation=rid),1,'same' if same_key else f'key-{index}')['bookingId']
            except HTTPException as exc: db.rollback(); return 'rejected'
    with ThreadPoolExecutor(max_workers=2) as pool: result=list(pool.map(writer,[1,2]))
    if same_key: assert result[0]==result[1]
    else: assert result.count('rejected')==1
    with Session(ready) as db:
        assert len(list(db.scalars(select(Booking))))==1 and len(list(db.scalars(select(Checkout))))==1


def test_checkout_and_deadline_are_immutable_and_failed_multi_seat_hold_rolls_back(ready):
    with Session(ready) as db:
        rid=reservations.hold(db,1,[1],2)[0]['reservation_id']
    with Session(ready) as db:
        with pytest.raises(HTTPException): reservations.hold(db,1,[2,1],1)
        db.rollback()
        assert db.scalar(select(SeatStatus).where(SeatStatus.seat_id==2)) is None
        reservations.release(db,1,[1],2,rid)
        new_id=reservations.hold(db,1,[1,2],1)[0]['reservation_id']
        created=bookings.create(db,request(reservation=new_id),1,'immutable')
    for query in [
        "UPDATE checkout_snapshots SET amount=1",
        "DELETE FROM checkout_snapshots",
        "UPDATE bookings SET total_amount=1",
        "UPDATE reservations SET expires_at=expires_at+interval '1 minute'",
        "UPDATE tickets SET price=1",
        "UPDATE tickets SET seat_id=99 WHERE seat_id=1",
        "UPDATE tickets SET booking_id=999",
        "DELETE FROM tickets",
    ]:
        with pytest.raises(DBAPIError):
            with ready.begin() as conn: conn.execute(text(query))


def test_expiry_and_late_payment_are_serialized_and_cannot_consume_new_hold(ready,monkeypatch):
    monkeypatch.setattr(settings,'hold_seconds',2)
    with Session(ready) as db:
        rid=reservations.hold(db,1,[1,2],1)[0]['reservation_id']
        result=bookings.create(db,request(reservation=rid),1,'expires')
        booking=db.get(Booking,result['bookingId']); payment=PaymentRepository.create_attempt(db,booking); payload=params(payment); bid=booking.id; db.commit()
    wall.sleep(2.1)
    barrier=Barrier(2)
    def run(index):
        barrier.wait(timeout=10)
        if index==0: return tick(ready)
        with Session(ready) as db: return PaymentService.confirm_vnpay_payment(db,bid,'00',payload)
    with ThreadPoolExecutor(max_workers=2) as pool: list(pool.map(run,[0,1]))
    with Session(ready) as db:
        assert db.get(Booking,bid).booking_status=='EXPIRED'
        assert db.scalar(select(Payment)).status=='PAID'
        expired_tickets=list(db.scalars(select(Ticket).where(Ticket.booking_id==bid)))
        assert len(expired_tickets)==2 and all(t.status=='CANCELLED' and t.ticket_code is None and t.issued_at is None for t in expired_tickets)
        new_id=reservations.hold(db,1,[1,2],1)[0]['reservation_id']; assert new_id!=rid
        PaymentService.confirm_vnpay_payment(db,bid,'00',payload)
        assert {s.reservation_id for s in db.scalars(select(SeatStatus))}=={new_id}
        assert {s.status for s in db.scalars(select(SeatStatus))}=={'HOLD'}


def test_store_has_no_external_domain_tables_or_imports(ready):
    from pathlib import Path
    for path in (Path(__file__).resolve().parents[1]/'src').rglob('*.py'):
        content=path.read_text()
        assert 'from app.' not in content and 'import app.' not in content
    from sqlalchemy import inspect
    with ready.connect() as conn: schema=conn.exec_driver_sql('select current_schema()').scalar_one()
    names=set(inspect(ready).get_table_names(schema=schema))
    assert not names & {'users','films','showtimes','seats','theaters','reviews','ai_conversations'}


def test_failure_after_provider_validation_preserves_paid_evidence_and_retries_once(ready,monkeypatch):
    with Session(ready) as db:
        rid=reservations.hold(db,1,[1,2],1)[0]['reservation_id']
        result=bookings.create(db,request(reservation=rid),1,'failure')
        booking=db.get(Booking,result['bookingId']); attempt=PaymentRepository.create_attempt(db,booking); payload=params(attempt); bid=booking.id; db.commit()
    from booking_service.tickets import TicketService
    original=TicketService.issue_for_booking
    def fail(*args): raise RuntimeError('Injected ticket failure')
    monkeypatch.setattr(TicketService,'issue_for_booking',fail)
    with Session(ready) as db:
        with pytest.raises(HTTPException): PaymentService.confirm_vnpay_payment(db,bid,'00',payload)
        assert db.get(Booking,bid).payment_status=='PENDING'
        assert db.scalar(select(Payment)).status=='PAID'
        pending_tickets=list(db.scalars(select(Ticket).where(Ticket.booking_id==bid)))
        assert len(pending_tickets)==2 and all(t.status=='PENDING' and t.ticket_code is None and t.issued_at is None for t in pending_tickets) and len(list(db.scalars(select(OutboxRecord))))==1
    monkeypatch.setattr(TicketService,'issue_for_booking',original)
    with Session(ready) as db:
        assert PaymentService.confirm_vnpay_payment(db,bid,'00',payload)['status']=='success'
        assert PaymentService.confirm_vnpay_payment(db,bid,'00',payload)['status']=='success'
        issued_tickets=list(db.scalars(select(Ticket).where(Ticket.booking_id==bid,Ticket.status=='ISSUED')))
        assert len(issued_tickets)==2 and all(t.ticket_code and t.issued_at for t in issued_tickets) and len(list(db.scalars(select(OutboxRecord))))==3



def test_showtime_facts_apply_start_time_before_limit(booking_store):
    day = date.today() + timedelta(days=3)
    earlier_shows = [(identifier, time(19, 30), True) for identifier in range(10, 31)]
    with Session(booking_store) as db:
        for identifier, start, is_open in [(1, time(21), True), (2, time(20, 15), True),
                                           (3, time(20, 10), False), *earlier_shows]:
            db.add(SalesConfiguration(showtime_id=identifier, sales_version=1, digest="a" * 64,
                                      film_id=1, theater_id=2, room_id=identifier, show_date=day,
                                      start_time=start, end_time=time(23), status="ACTIVE",
                                      snapshot={"film": {"format_name": "2D"}}))
            db.add(SalesGate(showtime_id=identifier, sales_version=1, is_open=is_open))
        db.commit()

    from cinema_platform.auth import hash_service_key

    ai_key = "a" * 32
    payment_key = "p" * 32
    app = create_app(
        Settings(
            service_key="b" * 32,
            caller_key_hashes={
                "ai": hash_service_key(ai_key),
                "payment": hash_service_key(payment_key),
            },
        ),
        engine=booking_store,
    )
    payload = {"call": {"name": "get_showtimes", "context": {"film_id": 1, "theater_id": 2,
                                                            "show_date": day.isoformat()}}}
    headers = {"X-Service-Key": ai_key}
    path = "/internal/v1/booking-read/tool"
    with TestClient(app) as client:
        response = client.post(path, json=payload, headers=headers)
        assert response.status_code == 200, response.text
        assert [row["id"] for row in response.json()] == [f"showtime:{identifier}" for identifier in range(10, 30)]

        # Same AI key must be rejected with 403 on payment and sales endpoints; payment key cannot call AI tool.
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


@pytest.mark.parametrize("booking_store", ["booking_006"], indirect=True)
def test_upgrade_booking_006_to_007_merges_booking_details_and_preserves_reporting(booking_store):
    import json
    from datetime import datetime, timezone
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    stamp = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
    used_at = datetime(2026, 11, 20, 12, 30, tzinfo=timezone.utc)
    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    pub = SalesSnapshot(
        showtime_id=1, sales_version=1, catalog_binding_id=uuid4(), film_id=101, format_id=201,
        film=dict(id=101, title='Upgrade Film', catalog_version=1, format_ids=[201], format_name='2D'),
        room=dict(id=301, theater_id=401, name='Room 1', capacity=10, status='ACTIVE'),
        theater=dict(id=401, name='Theater 1', address='Addr', city='City'),
        show_date=date.today() + timedelta(days=5), start_time=time(18), end_time=time(20),
        status='ACTIVE', seat_count=5,
        seats=[dict(id=i, seat_name=f'A{i}', seat_type_id=501, seat_type='Standard',
                    price=f'{70000 + i * 5000}.00', status='ACTIVE') for i in range(1, 6)],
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
        for tbl in ("reservations", "bookings", "booking_details", "tickets", "seat_status"):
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
            INSERT INTO booking_details(id,booking_id,seat_id,price) VALUES
              (11,1,1,75000.00),(12,1,2,80000.00),
              (13,2,3,85000.00),(14,2,4,90000.00),
              (15,3,5,95000.00)
        """))
        conn.execute(text("""
            INSERT INTO tickets(id,booking_detail_id,ticket_code,status,issued_at,used_at) VALUES
              (101,11,'HIST-CODE-1','ISSUED',:stamp,NULL),
              (102,12,'HIST-CODE-2','USED',:stamp,:used_at)
        """), {"stamp": stamp, "used_at": used_at})
        conn.execute(text("SELECT setval(pg_get_serial_sequence('tickets','id'), 102, true)"))
        for tbl in ("reservations", "bookings", "booking_details", "tickets", "seat_status"):
            conn.execute(text(f"ALTER TABLE {tbl} ENABLE TRIGGER USER"))

    def normalize(payload):
        return {**payload, "seats": sorted(payload["seats"], key=lambda s: s["seat_id"])}

    with booking_store.connect() as conn:
        before_export = {
            row["key"]: normalize(row["payload"])
            for row in conn.execute(text("SELECT key, payload FROM reporting_export WHERE kind='booking'")).mappings()
        }

    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "booking_007")

    inspector = inspect(booking_store)
    assert not inspector.has_table("booking_details")
    ticket_cols = {c["name"] for c in inspector.get_columns("tickets")}
    assert "booking_detail_id" not in ticket_cols
    assert {"booking_id", "seat_id", "price", "ticket_code", "status", "issued_at", "used_at"} <= ticket_cols

    with Session(booking_store) as db:
        all_tickets = list(db.scalars(select(Ticket).order_by(Ticket.booking_id, Ticket.seat_id)))
        assert len(all_tickets) == 5
        t1, t2, t3, t4, t5 = all_tickets
        assert (t1.id, t1.booking_id, t1.seat_id, t1.price, t1.status, t1.ticket_code, t1.issued_at, t1.used_at) == (
            101, 1, 1, Decimal("75000.00"), "ISSUED", "HIST-CODE-1", stamp, None
        )
        assert (t2.id, t2.booking_id, t2.seat_id, t2.price, t2.status, t2.ticket_code, t2.issued_at, t2.used_at) == (
            102, 1, 2, Decimal("80000.00"), "USED", "HIST-CODE-2", stamp, used_at
        )
        assert (t3.booking_id, t3.seat_id, t3.price, t3.status, t3.ticket_code, t3.issued_at) == (
            2, 3, Decimal("85000.00"), "PENDING", None, None
        )
        assert (t4.booking_id, t4.seat_id, t4.price, t4.status, t4.ticket_code, t4.issued_at) == (
            2, 4, Decimal("90000.00"), "PENDING", None, None
        )
        assert (t5.booking_id, t5.seat_id, t5.price, t5.status, t5.ticket_code, t5.issued_at) == (
            3, 5, Decimal("95000.00"), "CANCELLED", None, None
        )

    with booking_store.connect() as conn:
        after_export = {
            row["key"]: normalize(row["payload"])
            for row in conn.execute(text("SELECT key, payload FROM reporting_export WHERE kind='booking'")).mappings()
        }
    assert after_export == before_export

    for forbidden in [
        "UPDATE tickets SET ticket_code='ILLEGAL' WHERE booking_id=2 AND seat_id=3",
        "UPDATE tickets SET ticket_code=NULL WHERE id=101",
        "UPDATE tickets SET price=1 WHERE id=101",
        "UPDATE tickets SET seat_id=9 WHERE id=101",
        "UPDATE tickets SET booking_id=2 WHERE id=101",
        "DELETE FROM tickets WHERE id=101",
    ]:
        with pytest.raises(DBAPIError):
            with booking_store.begin() as conn:
                conn.execute(text(forbidden))


def test_create_booking_ticket_line_boundaries(booking_store, monkeypatch):
    pub = SalesSnapshot(
        showtime_id=1, sales_version=1, catalog_binding_id=uuid4(), film_id=2000001, format_id=2000002,
        film=dict(id=2000001, title='Boundary Film', catalog_version=1, format_ids=[2000002], format_name='2D'),
        room=dict(id=2000003, theater_id=2000004, name='Big Room', capacity=25, status='ACTIVE'),
        theater=dict(id=2000004, name='Boundary Theater', address='Test', city='Test'),
        show_date=date.today() + timedelta(days=5), start_time=time(18), end_time=time(20),
        status='ACTIVE', seat_count=22,
        seats=[dict(id=i, seat_name=f'A{i}', seat_type_id=100, seat_type='Standard', price='50000.00', status='ACTIVE')
               for i in range(1, 23)],
    )
    with Session(booking_store) as db:
        sales.close(db, 1, 1)
        sales.install(db, pub, pub.digest(), 2)
        sales.open_sales(db, 1, 1, pub.digest(), 3)
    monkeypatch.setattr('booking_service.bookings.contact', lambda uid: SimpleNamespace(full_name='Test', email='test@example.test', phone=None))

    state = dict(user_id=1, role='USER', is_active=True, permissions=[])
    app = create_app(
        Settings(writes_enabled=True, hash_secret='isolated-custom-merchant-key-32-characters'),
        engine=booking_store,
        auth_transport=httpx.MockTransport(lambda _: httpx.Response(200, json=state)),
    )
    headers = {'Authorization': 'Bearer isolated-token'}

    def body(seats, *, user_id=1, showtime_id=1, reservation_id=None):
        total = max(len(seats), 1) * 50000
        return dict(
            userId=user_id, showtimeId=showtime_id, totalAmount=total, paymentMethod='Online',
            reservationId=reservation_id, seats=[dict(seat_id=s, price=50000) for s in seats],
        )

    with TestClient(app) as client:
        # 0 seats -> 422
        assert client.post('/bookings', headers=headers, json=body([])).status_code == 422
        # 21 seats -> 400
        assert client.post('/bookings', headers=headers, json=body(list(range(1, 22)))).status_code == 400
        # Duplicate seat -> 400
        assert client.post('/bookings', headers=headers, json=body([1, 1])).status_code == 400
        # Wrong userId -> 403
        assert client.post('/bookings', headers=headers, json=body([1], user_id=99)).status_code == 403
        # Unopened showtime -> 409
        assert client.post('/bookings', headers=headers, json=body([1], showtime_id=999)).status_code == 409

        # 1 seat -> 201 + 1 PENDING ticket hidden from /tickets/booking/{id}
        hold1 = client.post('/seats/hold', headers=headers, json=dict(showtime_id=1, seat_ids=[1]))
        assert hold1.status_code == 200, hold1.text
        res1 = hold1.json()[0]['reservation_id']
        created1 = client.post('/bookings', headers={**headers, 'Idempotency-Key': 'boundary-1'},
                               json=body([1], reservation_id=res1))
        assert created1.status_code == 201, created1.text
        bid1 = created1.json()['bookingId']
        assert client.get(f'/tickets/booking/{bid1}', headers=headers).json() == []

        # 20 seats -> 201 + 20 PENDING tickets (different user to hold independently)
        state['user_id'] = 2
        seats20 = list(range(2, 22))
        hold20 = client.post('/seats/hold', headers=headers, json=dict(showtime_id=1, seat_ids=seats20))
        assert hold20.status_code == 200, hold20.text
        res20 = hold20.json()[0]['reservation_id']
        created20 = client.post('/bookings', headers={**headers, 'Idempotency-Key': 'boundary-20'},
                                json=body(seats20, user_id=2, reservation_id=res20))
        assert created20.status_code == 201, created20.text
        bid20 = created20.json()['bookingId']
        assert client.get(f'/tickets/booking/{bid20}', headers=headers).json() == []

    with Session(booking_store) as db:
        t1 = list(db.scalars(select(Ticket).where(Ticket.booking_id == bid1)))
        t20 = list(db.scalars(select(Ticket).where(Ticket.booking_id == bid20)))
        assert len(t1) == 1 and all(t.status == 'PENDING' and t.ticket_code is None for t in t1)
        assert len(t20) == 20 and all(t.status == 'PENDING' and t.ticket_code is None for t in t20)
