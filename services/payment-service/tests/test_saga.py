from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4
import hashlib,hmac,urllib.parse,time,os
import httpx,pika,pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select,text,func
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session
from cinema_platform import outbox
from cinema_platform.auth import hash_service_key
from cinema_platform.events import EventEnvelope,OutboxRecord,InboxRecord,ReplayAudit
from cinema_platform.outbox import relay_one
from cinema_platform.broker import Publisher,connect
from cinema_platform.payment_contracts import CheckoutFact
from booking_service.config import Settings as BookingSettings,settings as booking_settings
from booking_service.main import create_app as booking_app
from booking_service import bookings,reservations,payment_saga
from booking_service.models import Booking,Ticket,SeatStatus
from test_booking import request
from payment_service.config import Settings,settings
from payment_service.main import create_app
from payment_service.models import Payment, now
from payment_service import clients,service,reconcile

BOOKING_KEY='isolated-booking-service-key-32-characters-test-only'
PAYMENT_KEY='isolated-payment-service-key-32-characters-test-only'
REPORTING_KEY='isolated-reporting-service-key-32-characters-test-only'
AI_KEY='isolated-ai-service-key-32-characters-test-only'
KEY=REPORTING_KEY
AUTH={'Authorization':'Bearer isolated-token'}

@pytest.fixture
def pair(ready,payment_store,monkeypatch):
    state=dict(user_id=1,role='USER',is_active=True,permissions=[])
    booking_hashes={'ai':hash_service_key(AI_KEY),'booking':hash_service_key(BOOKING_KEY),'payment':hash_service_key(PAYMENT_KEY),'reporting':hash_service_key(REPORTING_KEY)}
    payment_hashes={'payment':hash_service_key(PAYMENT_KEY),'reporting':hash_service_key(REPORTING_KEY)}
    ba=booking_app(BookingSettings(service_key=BOOKING_KEY,caller_key_hashes=booking_hashes,writes_enabled=True),engine=ready,auth_transport=httpx.MockTransport(lambda r:httpx.Response(200,json=state)))
    cfg=Settings(service_key=PAYMENT_KEY,caller_key_hashes=payment_hashes,writes_enabled=True,tmn_code='isolated-test-merchant',hash_secret='isolated-test-payment-key')
    pa=create_app(cfg,engine=payment_store,auth_transport=httpx.MockTransport(lambda r:httpx.Response(200,json=state)))
    with TestClient(ba) as bc,TestClient(pa) as pc:
        def call(path):
            res=bc.get(path,headers={'X-Service-Key':PAYMENT_KEY})
            if res.status_code!=200: raise HTTPException(res.status_code,'Booking unavailable')
            return res.json()
        monkeypatch.setattr(clients,'booking_call',call)
        yield SimpleNamespace(book=ready,pay=payment_store,bc=bc,pc=pc,state=state,cfg=cfg)



def test_payment_importer_can_read_booking_freeze_state(pair):
    path='/internal/v1/migration/state'
    assert pair.bc.get(path).status_code==401
    assert pair.bc.get(path,headers={'X-Service-Key':AI_KEY}).status_code==403
    response=pair.bc.get(path,headers={'X-Service-Key':PAYMENT_KEY})
    assert response.status_code==200,response.text
    assert response.json()=={'writes_enabled':True}

def new_order(pair,ids=(1,2),key=None):
    with Session(pair.book) as db:
        reservations.hold(db,1,list(ids),1)
        return bookings.create(db,request(ids=ids,total=75000*len(ids)),1,key or uuid4().hex)['bookingId']


def start(pair,bid):
    res=pair.pc.post('/payment/vnpay-url',headers=AUTH,json={'bookingId':bid,'totalAmount':1})
    assert res.status_code==200,res.text
    params=dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(res.json()['paymentUrl']).query))
    return params


def signed(pair,params,**changes):
    body={k:v for k,v in params.items() if k in {'vnp_TxnRef','vnp_TmnCode','vnp_Amount'}}
    body.update(vnp_ResponseCode='00',vnp_TransactionStatus='00',vnp_TransactionNo=uuid4().hex)
    body.update(changes)
    raw='&'.join(f'{k}={urllib.parse.quote_plus(str(v))}' for k,v in sorted(body.items()))
    body['vnp_SecureHash']=hmac.new(pair.cfg.hash_secret.encode(),raw.encode(),hashlib.sha512).hexdigest()
    return body


def capture(pair,bid,**changes):
    body=signed(pair,start(pair,bid),**changes)
    result=pair.pc.get('/payment/vnpay-ipn',params=body)
    assert result.json()['RspCode'] in {'00','04'},result.text
    return body


def event_from(engine,kind):
    with Session(engine) as db:
        row=db.scalar(select(OutboxRecord).where(OutboxRecord.event_type==kind).order_by(OutboxRecord.created_at.desc()))
        return EventEnvelope.model_validate(row.payload)


def deliver(pair,event=None):
    with Session(pair.book) as db,db.begin(): payment_saga.receive(db,event or event_from(pair.pay,'PaymentCaptured.v1'))
    result=event_from(pair.book,'PaymentBookingResult.v1')
    with Session(pair.pay) as db,db.begin(): service.receive_result(db,result)
    return result


@pytest.mark.parametrize('first',['return','ipn'])
def test_signed_callback_orders_duplicates_and_lost_response(pair,first):
    bid=new_order(pair); url=start(pair,bid)
    assert url['vnp_Amount']=='15000000'
    assert start(pair,bid)['vnp_TxnRef']==url['vnp_TxnRef']
    body=signed(pair,url)
    route='/payment/vnpay-'+first
    assert pair.pc.post(route,json=body).status_code==200
    # Provider commit is independent of Booking/broker. Retry after a lost HTTP response.
    assert pair.pc.post('/payment/vnpay-return',json=body).json()['fulfillment_status']=='PROCESSING'
    assert pair.pc.get('/payment/vnpay-ipn',params=body).json()['RspCode']=='02'
    with Session(pair.book) as db:
        assert len(list(db.scalars(select(Ticket).where(Ticket.status=='ISSUED'))))==0
    event=event_from(pair.pay,'PaymentCaptured.v1'); result=deliver(pair,event)
    for _ in range(2):
        with Session(pair.book) as db,db.begin(): assert payment_saga.receive(db,event) is False
        with Session(pair.pay) as db,db.begin(): assert service.receive_result(db,result) is False
    response=pair.pc.post('/payment/vnpay-return',json=body).json()
    assert response['fulfillment_status']=='ISSUED' and response['status']=='success' and response['booking'] is None
    with Session(pair.book) as db:
        assert len(list(db.scalars(select(Ticket).where(Ticket.status=='ISSUED'))))==2
        assert db.get(Booking,bid).booking_status=='CONFIRMED'
        assert not __import__('sqlalchemy').inspect(db.connection()).has_table('payments')
        assert len(list(db.scalars(select(OutboxRecord).where(OutboxRecord.event_type=='PaymentBookingResult.v1'))))==1
        assert len(list(db.scalars(select(OutboxRecord).where(OutboxRecord.event_type=='BookingConfirmationEmailRequested.v1'))))==1
    with Session(pair.pay) as db:
        payment = db.scalar(select(Payment))
        assert payment.status == 'PAID' and payment.transaction_ref == body['vnp_TransactionNo']
        assert payment.fulfillment_outcome == 'CONFIRMED'
        assert db.scalar(select(func.count()).select_from(Payment)) == 1
        assert len(list(db.scalars(select(OutboxRecord))))==1


def test_bad_signature_merchant_amount_and_callback_reordering(pair):
    bid=new_order(pair); url=start(pair,bid)
    valid=signed(pair,url); invalid={**valid,'vnp_Amount':'100'}
    assert pair.pc.post('/payment/vnpay-return',json=invalid).status_code==400
    assert pair.pc.post('/payment/vnpay-ipn',json=invalid).json()['RspCode']=='97'
    assert pair.pc.post('/payment/vnpay-return',json=signed(pair,url,vnp_TmnCode='other')).status_code==400
    assert pair.pc.get('/payment/vnpay-return',params=[*valid.items(),('vnp_Amount','1')]).status_code==400
    with Session(pair.pay) as db: assert db.scalar(select(Payment)).status=='PENDING'
    wrong=signed(pair,url,vnp_Amount='15000001')
    assert pair.pc.post('/payment/vnpay-ipn',json=wrong).json()['RspCode']=='04'
    assert pair.pc.post('/payment/vnpay-ipn',json=wrong).json()['RspCode']=='04'
    result=deliver(pair)
    assert result.data['reason']=='AMOUNT_MISMATCH'
    failed=signed(pair,url,vnp_ResponseCode='24',vnp_TransactionStatus='02')
    pair.pc.post('/payment/vnpay-return',json=failed)
    with Session(pair.pay) as db:
        payment = db.scalar(select(Payment))
        assert payment.status=='PAID'
        assert payment.reconciliation_status=='OPEN' and payment.reconciliation_reason=='AMOUNT_MISMATCH'
        assert payment.reconciliation_detail['collected']=='150000.01'
        assert payment.reconciliation_detail['other_reasons']==['BOOKING_REJECTED']
    extra=signed(pair,url,vnp_Amount='15000000')
    assert pair.pc.post('/payment/vnpay-ipn',json=extra).json()['RspCode']=='00'
    assert pair.pc.post('/payment/vnpay-ipn',json=extra).json()['RspCode']=='02'
    extra2=signed(pair,url,vnp_Amount='15000000')
    assert pair.pc.post('/payment/vnpay-ipn',json=extra2).json()['RspCode']=='00'
    with Session(pair.pay) as db:
        payment = db.scalar(select(Payment))
        assert payment.reconciliation_reason=='AMOUNT_MISMATCH'
        assert 'ADDITIONAL_COLLECTION' in payment.reconciliation_detail['other_reasons']
        assert len(payment.reconciliation_detail['extra_collections'])==2
    with Session(pair.book) as db:
        assert db.get(Booking,bid).payment_status=='PAID' and not list(db.scalars(select(Ticket).where(Ticket.status.in_(['ISSUED','USED']))))
    data=pair.pc.get(f'/payment/status/{bid}',headers=AUTH).json()
    assert data['fulfillment_status']=='REQUIRES_REVIEW' and data['requires_review']


def test_auth_private_checkout_and_single_owner_fence(pair):
    bid=new_order(pair)
    assert pair.pc.post('/payment/vnpay-url',json={'bookingId':bid}).status_code==401
    assert pair.bc.get(f'/internal/v1/checkouts/{bid}').status_code==401
    assert pair.bc.get(f'/internal/v1/checkouts/{bid}',headers={'X-Service-Key':AI_KEY}).status_code==403
    assert pair.bc.get('/internal/v1/payment-results/1',headers={'X-Service-Key':AI_KEY}).status_code==403
    before_status = pair.pc.get(f'/payment/status/{bid}',headers=AUTH).json()
    assert before_status['fulfillment_status']=='AWAITING_PAYMENT' and before_status['payment_method']=='Online'
    with Session(pair.pay) as db: assert db.scalar(select(func.count()).select_from(Payment))==0
    pair.state['user_id']=2
    assert pair.pc.post('/payment/vnpay-url',headers=AUTH,json={'bookingId':bid}).status_code==403
    assert pair.pc.get(f'/payment/status/{bid}',headers=AUTH).status_code==403
    pair.state['user_id']=1; start(pair,bid)
    assert pair.pc.get(f'/payment/status/{bid}',headers=AUTH).json()['payment_method']=='Online'
    pair.state['user_id']=2
    assert pair.pc.get(f'/payment/status/{bid}',headers=AUTH).status_code==403
    assert pair.pc.get('/admin/payment-reconciliation',headers=AUTH).status_code==403
    assert pair.bc.post('/payment/vnpay-url',headers=AUTH,json={'bookingId':bid}).status_code==404
    with pytest.raises(DBAPIError):
        with pair.book.begin() as conn: conn.execute(text("INSERT INTO payments(booking_id,provider,payment_method,merchant_ref,amount,currency,status,created_at,updated_at,checkout_version) VALUES (:id,'VNPAY','VNPAY','forbidden',150000,'VND','PENDING',now(),now(),1)"),{'id':bid})


def test_two_paid_attempts_never_duplicate_tickets_and_failure_is_not_booking_failure(pair):
    bid=new_order(pair); first=start(pair,bid)
    failure=signed(pair,first,vnp_ResponseCode='24',vnp_TransactionStatus='02')
    assert pair.pc.post('/payment/vnpay-return',json=failure).json()['provider_status']=='FAILED'
    with Session(pair.book) as db: assert db.get(Booking,bid).booking_status=='PENDING'
    second=start(pair,bid); assert first['vnp_TxnRef']!=second['vnp_TxnRef']
    pair.pc.post('/payment/vnpay-return',json=signed(pair,second)); deliver(pair)
    pair.pc.post('/payment/vnpay-return',json=signed(pair,first)); result=deliver(pair)
    assert result.data['reason']=='DUPLICATE_PAYMENT'
    with Session(pair.pay) as db:
        paid = list(db.scalars(select(Payment).where(Payment.status=='PAID').order_by(Payment.id)))
        assert len(paid)==2
        assert paid[0].reconciliation_reason=='DUPLICATE_PAYMENT' and paid[0].reconciliation_status=='OPEN'
    with Session(pair.book) as db:
        assert len(list(db.scalars(select(Ticket).where(Ticket.status=='ISSUED'))))==2 and db.get(Booking,bid).booking_status=='CONFIRMED'
        assert len(list(db.scalars(select(OutboxRecord).where(OutboxRecord.event_type=='PaymentBookingResult.v1'))))==2


def test_late_paid_cannot_take_seats_from_new_hold(pair,monkeypatch):
    monkeypatch.setattr(booking_settings,'hold_seconds',1)
    bid=new_order(pair); url=start(pair,bid); time.sleep(1.1)
    from booking_service.worker import tick
    tick(pair.book)
    with Session(pair.book) as db: new_exp=reservations.hold(db,1,[1,2],2)[0]['hold_expired_at']
    pair.pc.post('/payment/vnpay-return',json=signed(pair,url)); result=deliver(pair)
    assert result.data['reason']=='RESERVATION_EXPIRED'
    with Session(pair.book) as db:
        assert db.get(Booking,bid).payment_status=='PAID' and db.get(Booking,bid).booking_status=='EXPIRED'
        assert not list(db.scalars(select(Ticket).where(Ticket.status.in_(['ISSUED','USED']))))
        assert list(db.scalars(select(SeatStatus)))==[]
        assert all(owner==2 and expiry==new_exp for owner,_,expiry in reservations.showtime_holds(1,[1,2]).values())
    with Session(pair.pay) as db:
        payment = db.scalar(select(Payment))
        assert payment.fulfillment_outcome=='REJECTED' and payment.reconciliation_reason=='BOOKING_REJECTED' and payment.reconciliation_status=='OPEN'

def test_booking_transaction_rolls_back_tickets_inbox_and_outbox_then_recovers(pair,monkeypatch):
    bid=new_order(pair); capture(pair,bid); event=event_from(pair.pay,'PaymentCaptured.v1')
    original=payment_saga.booking_confirmed
    def crash(*args,**kwargs): raise RuntimeError('consumer crashed after ticket insert before commit')
    monkeypatch.setattr(payment_saga,'booking_confirmed',crash)
    with pytest.raises(RuntimeError):
        with Session(pair.book) as db,db.begin(): payment_saga.receive(db,event)
    with Session(pair.book) as db:
        assert not list(db.scalars(select(Ticket).where(Ticket.status.in_(['ISSUED','USED'])))) and not list(db.scalars(select(OutboxRecord).where(OutboxRecord.event_type=='PaymentBookingResult.v1'))) and not list(db.scalars(select(InboxRecord)))
        assert db.get(Booking,bid).booking_status=='PENDING'
        assert reservations.count_live_holds(1)==2
    monkeypatch.setattr(payment_saga,'booking_confirmed',original); deliver(pair,event)


def test_parallel_callback_and_capture_consumers_are_idempotent(pair):
    bid=new_order(pair); body=signed(pair,start(pair,bid))
    def callback(_): return pair.pc.post('/payment/vnpay-ipn',json=body).json()['RspCode']
    with ThreadPoolExecutor(4) as pool: assert sorted(pool.map(callback,range(4)))==['00','02','02','02']
    event=event_from(pair.pay,'PaymentCaptured.v1')
    def consume(_):
        with Session(pair.book) as db,db.begin(): return payment_saga.receive(db,event)
    with ThreadPoolExecutor(4) as pool: assert list(pool.map(consume,range(4))).count(True)==1
    with Session(pair.book) as db: assert len(list(db.scalars(select(Ticket).where(Ticket.status=='ISSUED'))))==2


def test_reconciliation_repairs_missing_result_and_audits_retry(pair,monkeypatch):
    bid=new_order(pair); capture(pair,bid)
    event=event_from(pair.pay,'PaymentCaptured.v1')
    with Session(pair.book) as db,db.begin(): payment_saga.receive(db,event)
    response=pair.bc.get(f"/internal/v1/payment-results/{event.data['payment_id']}",headers={'X-Service-Key':PAYMENT_KEY})
    assert response.status_code==200,response.text
    from cinema_platform.payment_contracts import BookingResult
    assert BookingResult.model_validate(response.json()).outcome=='CONFIRMED'
    assert reconcile.tick(pair.pay)==0
    assert pair.pc.get(f'/payment/status/{bid}',headers=AUTH).json()['fulfillment_status']=='ISSUED'
    # Poll again is stable and the later real broker ACK is harmless.
    reconcile.tick(pair.pay)
    with Session(pair.pay) as db,db.begin(): service.receive_result(db,event_from(pair.book,'PaymentBookingResult.v1'))
    with Session(pair.pay) as db,db.begin(): service.open_case(db,1,'EVENT_BLOCKED')
    pair.state['permissions']=['reports.view']
    res=pair.pc.get('/admin/payment-reconciliation',headers=AUTH); case=res.json()['items'][0]
    assert case['booking_id']==bid and case['expected_amount']=='150000.00' and case['provider_status']=='PAID'
    pair.state['permissions']=['payments.reconcile']
    assert pair.pc.post('/admin/payment-reconciliation/'+case['id']+'/retry',headers=AUTH,json={'reason':'   '}).status_code==422
    res=pair.pc.post('/admin/payment-reconciliation/'+case['id']+'/retry',headers=AUTH,json={'reason':'Verify delivery after broker recovery'})
    assert res.status_code==200 and res.json()['queued']
    with Session(pair.pay) as db: assert db.scalar(select(ReplayAudit)).reason=='Verify delivery after broker recovery'


def test_reconciliation_list_and_retry_permissions(pair):
    capture(pair, new_order(pair))
    with Session(pair.pay) as db, db.begin():
        row = db.scalars(select(OutboxRecord)).one()
        row.status, row.attempts, row.last_error = "BLOCKED", 5, "ConnectionError"
        event_id, available_at, payload = row.event_id, row.available_at, row.payload
        case_id = str(service.open_case(db, 1, "EVENT_BLOCKED").id)

    list_path = "/admin/payment-reconciliation"
    retry_path = f"{list_path}/{case_id}/retry"
    reason = "Verify delivery after broker recovery"
    for permissions, status in (
        ([], 403),
        (["reports.view"], 200),
        (["payments.reconcile"], 200),
        (["reports.view", "payments.reconcile"], 200),
    ):
        pair.state["permissions"] = permissions
        response = pair.pc.get(list_path, headers=AUTH)
        assert response.status_code == status
        if status == 200:
            assert [item["id"] for item in response.json()["items"]] == [case_id]

    for permissions in ([], ["reports.view"]):
        pair.state["permissions"] = permissions
        response = pair.pc.post(retry_path, headers=AUTH, json={"reason": reason})
        assert response.status_code == 403
        with Session(pair.pay) as db:
            row = db.scalars(select(OutboxRecord)).one()
            assert (row.event_id, row.payload, row.available_at) == (event_id, payload, available_at)
            assert (row.status, row.attempts, row.last_error) == ("BLOCKED", 5, "ConnectionError")
            assert db.scalar(select(ReplayAudit)) is None

    pair.state.update(user_id=42, permissions=["payments.reconcile"])
    response = pair.pc.post(retry_path, headers=AUTH, json={"reason": reason})
    assert response.status_code == 200 and response.json()["queued"] is True
    with Session(pair.pay) as db:
        row = db.scalars(select(OutboxRecord)).one()
        assert (row.event_id, row.payload) == (event_id, payload)
        assert (row.status, row.attempts, row.last_error) == ("PENDING", 0, None)
        audit = db.scalars(select(ReplayAudit)).one()
        assert (audit.record_id, audit.actor, audit.reason) == (case_id, "user:42", reason)


@pytest.mark.parametrize("expired", [False, True])
def test_reconciliation_retry_preserves_relay_claim(pair, expired, monkeypatch):
    capture(pair, new_order(pair))
    token = str(uuid4())
    clock = now() + timedelta(seconds=31)
    expiry = clock + timedelta(seconds=-1 if expired else 60)
    monkeypatch.setattr(reconcile, "now", lambda: clock)
    with Session(pair.pay) as db, db.begin():
        row = db.scalar(select(OutboxRecord))
        row.status, row.attempts, row.lease_token, row.lease_until = "PUBLISHING", 1, token, expiry
        payment = service.open_case(db, 1, "PAID_UNCONFIRMED", detail={"auto_capture_retries": 1})
        case_id = str(payment.id)

    assert reconcile.tick(pair.pay) == 1
    pair.state["permissions"] = ["payments.reconcile"]
    response = pair.pc.post(
        f"/admin/payment-reconciliation/{case_id}/retry", headers=AUTH,
        json={"reason": "Verify delivery after broker recovery"},
    )

    assert response.status_code == 200 and response.json()["queued"] is False
    with Session(pair.pay) as db:
        row = db.scalar(select(OutboxRecord))
        assert row.status == "PUBLISHING" and row.attempts == 1
        assert row.lease_token == token and row.lease_until == expiry
        payment = db.get(Payment, int(case_id))
        assert payment.status == "PAID"
        assert db.scalar(select(ReplayAudit)).record_id == case_id
        assert payment.reconciliation_detail["auto_capture_retries"] == 1


def test_automatic_capture_retry_requires_current_old_publish_marker(pair, monkeypatch):
    capture(pair, new_order(pair))
    assert relay_one(pair.pay, lambda *_: None)
    clock = now() + timedelta(seconds=31)
    monkeypatch.setattr(reconcile, "now", lambda: clock)

    with Session(pair.pay) as db, db.begin():
        row = db.scalar(select(OutboxRecord))
        event_id, published_at = row.event_id, row.published_at
        row.published_at = None
    assert reconcile.tick(pair.pay) == 1
    with Session(pair.pay) as db, db.begin():
        row = db.get(OutboxRecord, event_id)
        assert row.status == "PUBLISHED" and row.attempts == 1
        assert (db.scalar(select(Payment)).reconciliation_detail or {}).get("auto_capture_retries", 0) == 0
        row.published_at = published_at

    retry_capture = reconcile.retry_capture

    def retry_after_concurrent_publish(db, payment_id, *, published_before):
        with Session(pair.pay) as concurrent, concurrent.begin():
            concurrent.get(OutboxRecord, event_id).published_at = clock
        return retry_capture(db, payment_id, published_before=published_before)

    with monkeypatch.context() as patch:
        patch.setattr(reconcile, "retry_capture", retry_after_concurrent_publish)
        assert reconcile.tick(pair.pay) == 1
    with Session(pair.pay) as db, db.begin():
        row = db.get(OutboxRecord, event_id)
        assert row.status == "PUBLISHED" and row.published_at == clock
        assert (db.scalar(select(Payment)).reconciliation_detail or {}).get("auto_capture_retries", 0) == 0
        row.published_at = published_at

    assert reconcile.tick(pair.pay) == 1
    with Session(pair.pay) as db:
        row = db.get(OutboxRecord, event_id)
        assert row.status == "PENDING" and row.attempts == 0
        assert db.scalar(select(Payment)).reconciliation_detail["auto_capture_retries"] == 1


def test_automatic_capture_retry_backoff_and_exhaustion(pair, monkeypatch):
    capture(pair, new_order(pair))
    clock = now()
    monkeypatch.setattr(reconcile, "now", lambda: clock)
    monkeypatch.setattr(outbox, "utcnow", lambda: clock)
    published = []

    def publish(_destination, event):
        published.append(event)

    assert relay_one(pair.pay, publish)
    with Session(pair.pay) as db, db.begin():
        payment = service.open_case(db, 1, "PAID_UNCONFIRMED", detail={"note": "preserved"})
        case_id = str(payment.id)

    for completed, delay in enumerate((30, 60, 120)):
        due = clock + timedelta(seconds=delay)
        clock = due - timedelta(microseconds=1)
        assert reconcile.tick(pair.pay) == 1
        with Session(pair.pay) as db:
            assert db.scalar(select(OutboxRecord)).status == "PUBLISHED"
            assert db.get(Payment, int(case_id)).reconciliation_detail.get("auto_capture_retries", 0) == completed

        clock = due
        assert reconcile.tick(pair.pay) == 1
        # A delayed relay must not let the next delay start at requeue time.
        clock += timedelta(seconds=delay + 7)
        assert reconcile.tick(pair.pay) == 1
        with Session(pair.pay) as db:
            row = db.scalar(select(OutboxRecord))
            assert row.status == "PENDING" and row.attempts == 0 and row.available_at == due
            assert db.get(Payment, int(case_id)).reconciliation_detail == {"note": "preserved", "auto_capture_retries": completed + 1}
        assert relay_one(pair.pay, publish)

    clock += timedelta(minutes=10)
    assert reconcile.tick(pair.pay) == 1
    assert not relay_one(pair.pay, publish)
    assert published == [published[0]] * 4

    pair.state["permissions"] = ["payments.reconcile"]
    reason = "Verify delivery after the automated budget was used"
    response = pair.pc.post(
        f"/admin/payment-reconciliation/{case_id}/retry", headers=AUTH, json={"reason": reason},
    )
    assert response.status_code == 200 and response.json()["queued"] is True
    assert relay_one(pair.pay, publish)
    clock += timedelta(minutes=10)
    assert reconcile.tick(pair.pay) == 1
    assert not relay_one(pair.pay, publish)
    assert published == [published[0]] * 5

    # Booking confirms the payment but its result only reaches Payment over HTTP.
    with Session(pair.book) as db, db.begin():
        payment_saga.receive(db, published[0])
    assert reconcile.tick(pair.pay) == 0
    with Session(pair.pay) as db:
        payment = db.get(Payment, int(case_id))
        assert payment.reconciliation_status == "RESOLVED" and payment.reconciliation_detail == {"note": "preserved", "auto_capture_retries": 3}
        assert payment.fulfillment_outcome == "CONFIRMED"
        assert db.scalar(select(ReplayAudit)).reason == reason
        assert db.scalar(select(OutboxRecord)).status == "PUBLISHED"


def test_concurrent_reconciliation_uses_one_capture_retry(pair, monkeypatch):
    capture(pair, new_order(pair))
    assert relay_one(pair.pay, lambda *_: None)
    clock = now() + timedelta(seconds=31)
    monkeypatch.setattr(reconcile, "now", lambda: clock)
    both_polling = Barrier(2, timeout=5)

    def booking_unavailable(_path):
        both_polling.wait()
        raise HTTPException(503)

    monkeypatch.setattr(clients, "booking_call", booking_unavailable)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(reconcile.tick, pair.pay)
        second = pool.submit(reconcile.tick, pair.pay)
        assert first.result() == second.result() == 1

    with Session(pair.pay) as db:
        assert db.scalar(select(OutboxRecord)).status == "PENDING"
        assert db.scalars(select(Payment)).one().reconciliation_detail["auto_capture_retries"] == 1


def test_provider_evidence_and_ledger_are_immutable(pair):
    bid=new_order(pair); capture(pair,bid)
    for sql in [
        "UPDATE payments SET amount=1",
        "UPDATE payments SET user_id=99",
        f"UPDATE payments SET checkout_digest='{'b'*64}'",
        "UPDATE payments SET status='FAILED'",
        "UPDATE payments SET merchant_ref='rewrite'",
        "DELETE FROM payments",
    ]:
        with pytest.raises(DBAPIError):
            with pair.pay.begin() as conn: conn.execute(text(sql))
    with pair.pay.begin() as conn:
        conn.execute(text("UPDATE payments SET fulfillment_outcome='CONFIRMED', reconciliation_status='RESOLVED'"))


def test_real_broker_commit_before_ack_and_transport_outage(pair):
    bid=new_order(pair); capture(pair,bid)
    def unavailable(destination,event): raise ConnectionError('isolated broker unavailable')
    assert relay_one(pair.pay,unavailable,max_attempts=1)
    with Session(pair.pay) as db,db.begin():
        row=db.scalar(select(OutboxRecord)); assert row.status=='BLOCKED'
        assert db.scalar(select(Payment)).status=='PAID'
        reconcile.retry_capture(db,1)
    operator=connect(os.environ['TEST_AMQP_OPERATOR_PUBLIC']); channel=operator.channel()
    channel.queue_purge('booking.payment.v1')
    publisher=Publisher(os.environ['PAYMENT_AMQP_PUBLIC_URL'],os.environ['PAYMENT_AMQP_PUBLIC_URL'])
    try:
        assert relay_one(pair.pay,publisher)
        method,props,body=channel.basic_get('booking.payment.v1',auto_ack=False); assert method
        event=EventEnvelope.model_validate_json(body)
        with Session(pair.book) as db,db.begin(): assert payment_saga.receive(db,event)
        # Close with no ACK: a crashed consumer must redeliver committed work.
        channel.close(); channel=operator.channel()
        method,props,body=channel.basic_get('booking.payment.v1',auto_ack=False)
        assert method.redelivered
        with Session(pair.book) as db,db.begin(): assert payment_saga.receive(db,EventEnvelope.model_validate_json(body)) is False
        channel.basic_ack(method.delivery_tag)
        with Session(pair.book) as db: assert len(list(db.scalars(select(Ticket).where(Ticket.status=='ISSUED'))))==2
    finally: publisher.close(); operator.close()


def test_checkout_consumer_defers_outage_and_rejects_missing_checkout(pair, monkeypatch):
    from cinema_platform.consume import RetryableEventError
    from payment_service.worker import receive

    booking_id = new_order(pair)
    created = event_from(pair.book, 'CheckoutCreated.v1')

    def unavailable(_booking_id):
        raise HTTPException(503)

    def missing(_booking_id):
        raise HTTPException(404)

    monkeypatch.setattr(clients, 'checkout', unavailable)
    with pytest.raises(RetryableEventError), Session(pair.pay) as db, db.begin():
        receive(db, created)

    monkeypatch.setattr(clients, 'checkout', missing)
    with pytest.raises(ValueError), Session(pair.pay) as db, db.begin():
        receive(db, created)

    with Session(pair.pay) as db:
        assert db.scalar(select(func.count()).select_from(Payment)) == 0
        assert db.get(InboxRecord, ('payment.booking.v1', str(created.event_id))) is None


def test_checkout_events_delivered_out_of_order_do_not_reopen_expired_attempt(pair,monkeypatch):
    from payment_service.worker import receive
    monkeypatch.setattr(booking_settings,'hold_seconds',1)
    bid=new_order(pair); created=event_from(pair.book,'CheckoutCreated.v1'); start(pair,bid)
    time.sleep(1.1)
    from booking_service.worker import tick
    tick(pair.book); expired=event_from(pair.book,'BookingExpired.v1')
    with Session(pair.pay) as db,db.begin(): assert receive(db,expired)
    with Session(pair.pay) as db,db.begin(): assert receive(db,created)
    with Session(pair.pay) as db: assert db.scalar(select(Payment)).status=='CANCELLED'
    with Session(pair.pay) as db,db.begin(): assert receive(db,expired) is False


def test_reconciliation_detects_blocked_capture_without_downgrading_paid(pair,monkeypatch):
    bid=new_order(pair); capture(pair,bid)
    def unavailable(*args): raise ConnectionError()
    relay_one(pair.pay,unavailable,max_attempts=1)
    clock=now()+timedelta(seconds=31); monkeypatch.setattr(reconcile,'now',lambda:clock)
    assert reconcile.tick(pair.pay)==1
    with Session(pair.pay) as db:
        payment = db.scalar(select(Payment))
        assert payment.reconciliation_status=='OPEN' and payment.reconciliation_reason=='EVENT_BLOCKED'
        assert 'PAID_UNCONFIRMED' in payment.reconciliation_detail['other_reasons']
        assert payment.reconciliation_detail.get('auto_capture_retries', 0) == 0
        assert db.scalar(select(OutboxRecord)).status=='BLOCKED' and payment.status=='PAID'
    deliver(pair)
    with Session(pair.pay) as db: assert set(db.scalars(select(Payment.reconciliation_status)))=={'RESOLVED'}


def test_real_worker_processes_consume_only_owned_queues_and_dead_letter_poison(pair):
    import subprocess,sys
    bid=new_order(pair); capture(pair,bid)
    operator=connect(os.environ['TEST_AMQP_OPERATOR_PUBLIC']); channel=operator.channel()
    for queue in ['booking.payment.v1','booking.payment.v1.dead','payment.booking.v1','payment.booking.v1.dead']: channel.queue_purge(queue)
    env={**os.environ,'BOOKING_WRITES_ENABLED':'true','PAYMENT_WRITES_ENABLED':'true'}
    process=subprocess.Popen([sys.executable,'-m','booking_service.payment_consumer'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    payment_process=None
    pp=Publisher(os.environ['PAYMENT_AMQP_PUBLIC_URL'],os.environ['PAYMENT_AMQP_PUBLIC_URL'])
    bp=Publisher(os.environ['AMQP_PUBLIC_URL'],os.environ['AMQP_NOTIFICATION_URL'])
    try:
        relay_one(pair.pay,pp)
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            with Session(pair.book) as db:
                if db.scalar(select(func.count()).select_from(Ticket).where(Ticket.status=='ISSUED'))==2: break
            time.sleep(.1)
        else: pytest.fail('Booking consumer did not issue tickets')
        channel.basic_publish('cinema.events.v1','PaymentCaptured.v1',b'bad-json')
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            method,_,body=channel.basic_get('booking.payment.v1.dead',auto_ack=True)
            if method: assert body==b'bad-json'; break
            time.sleep(.1)
        else: pytest.fail('Poison capture did not reach DLQ')
        payment_process=subprocess.Popen([sys.executable,'-m','payment_service.worker'],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        # Publish only the Booking result. Checkout events are verified through HTTP
        # in a separate test, while this process has no network Booking fixture.
        result=event_from(pair.book,'PaymentBookingResult.v1'); bp('public',result)
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            with Session(pair.pay) as db:
                if db.get(Payment,1).fulfillment_outcome=='CONFIRMED': break
            time.sleep(.1)
        else: pytest.fail('Payment consumer did not record Booking acknowledgement')
    finally:
        process.terminate(); process.wait(timeout=10)
        if payment_process: payment_process.terminate(); payment_process.wait(timeout=10)
        pp.close(); bp.close(); operator.close()


def test_payment_runtime_has_no_booking_orm_or_foreign_db_credential():
    import ast
    from pathlib import Path
    root=Path(__file__).resolve().parents[1]/'src/payment_service'
    for path in root.glob('*.py'):
        if path.name=='migrate.py': continue
        code=path.read_text(); tree=ast.parse(code)
        for node in ast.walk(tree):
            if isinstance(node,ast.ImportFrom): assert not (node.module or '').startswith(('booking_service','app.'))
        assert 'SOURCE_DATABASE_URL' not in code and 'BOOKING_DATABASE_URL' not in code
    from payment_service.models import Base
    assert all(fk.column.table.name in Base.metadata.tables for table in Base.metadata.tables.values() for fk in table.foreign_keys)


def test_vnpay_url_uses_trusted_x_real_ip_and_falls_back_cleanly(pair):
    bid=new_order(pair)
    def ip_for(extra_headers):
        res=pair.pc.post('/payment/vnpay-url',headers={**AUTH,**extra_headers},json={'bookingId':bid})
        assert res.status_code==200,res.text
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(res.json()['paymentUrl']).query))['vnp_IpAddr']
    assert ip_for({'X-Real-IP':'203.0.113.42'})=='203.0.113.42'
    assert ip_for({'X-Real-IP':'::ffff:203.0.113.42'})=='203.0.113.42'
    assert ip_for({'X-Real-IP':'not-an-ip'})=='127.0.0.1'
    assert ip_for({})=='127.0.0.1'


def test_v1_payment_contracts_accept_legacy_reservation_id():
    from cinema_platform.payment_contracts import BookingResult, Captured

    common = dict(
        payment_id=1,
        booking_id=2,
        booking_version=1,
        checkout_digest='a' * 64,
        reservation_id=str(uuid4()),
    )
    captured = Captured.model_validate({
        **common,
        'amount': '75000.00',
        'currency': 'VND',
        'transaction_ref': 'legacy-txn',
        'collected_at': now().isoformat(),
    })
    result = BookingResult.model_validate({
        **common,
        'outcome': 'CONFIRMED',
        'reason': 'TICKETS_ISSUED',
    })
    assert 'reservation_id' not in captured.model_dump()
    assert 'reservation_id' not in result.model_dump()


def test_provider_reference_conflict_with_mismatch_deduplicates_retries(pair):
    b1 = new_order(pair, ids=(1,))
    first = capture(pair, b1)
    deliver(pair)
    b2 = new_order(pair, ids=(2,))
    params2 = start(pair, b2)
    second = signed(pair, params2, vnp_TransactionNo=first['vnp_TransactionNo'], vnp_Amount='7500001')
    assert pair.pc.post('/payment/vnpay-ipn', json=second).json()['RspCode'] == '04'
    assert pair.pc.post('/payment/vnpay-ipn', json=second).json()['RspCode'] == '04'
    extra = signed(pair, params2, vnp_Amount='7500000')
    assert pair.pc.post('/payment/vnpay-ipn', json=extra).json()['RspCode'] == '00'
    assert pair.pc.post('/payment/vnpay-ipn', json=second).json()['RspCode'] == '04'
    with Session(pair.pay) as db:
        p2 = db.scalars(select(Payment).where(Payment.booking_id == b2)).one()
        assert p2.fulfillment_outcome == 'REJECTED' and p2.fulfillment_reason == 'PROVIDER_REFERENCE_CONFLICT'
        assert p2.reconciliation_status == 'OPEN' and p2.reconciliation_reason == 'ADDITIONAL_COLLECTION'
        assert p2.reconciliation_detail['conflict_reference'] == first['vnp_TransactionNo']
        assert p2.reconciliation_detail['extra_collections'] == [{'txn': extra['vnp_TransactionNo'], 'amount': '75000.00'}]


def test_same_txn_amount_change_after_mismatch_is_not_treated_as_duplicate(pair):
    bid = new_order(pair)
    url = start(pair, bid)
    txn = uuid4().hex
    first = signed(pair, url, vnp_TransactionNo=txn, vnp_Amount='15000001')
    assert pair.pc.post('/payment/vnpay-ipn', json=first).json()['RspCode'] == '04'
    second = signed(pair, url, vnp_TransactionNo=txn, vnp_Amount='15000000')
    assert pair.pc.post('/payment/vnpay-ipn', json=second).json()['RspCode'] == '00'
    assert pair.pc.post('/payment/vnpay-ipn', json=second).json()['RspCode'] == '02'
    with Session(pair.pay) as db:
        payment = db.scalar(select(Payment))
        assert payment.reconciliation_reason == 'AMOUNT_MISMATCH'
        assert 'ADDITIONAL_COLLECTION' in payment.reconciliation_detail['other_reasons']
        assert payment.reconciliation_detail['extra_collections'] == [{'txn': txn, 'amount': '150000.00'}]


def test_duplicate_payment_references_primary_when_attempts_succeed_out_of_order(pair):
    bid = new_order(pair)
    p1_params = start(pair, bid)
    assert pair.pc.post('/payment/vnpay-return', json=signed(pair, p1_params, vnp_ResponseCode='24', vnp_TransactionStatus='02')).json()['provider_status'] == 'FAILED'
    p2_params = start(pair, bid)
    assert pair.pc.post('/payment/vnpay-return', json=signed(pair, p2_params, vnp_ResponseCode='24', vnp_TransactionStatus='02')).json()['provider_status'] == 'FAILED'
    p3_params = start(pair, bid)
    assert pair.pc.post('/payment/vnpay-ipn', json=signed(pair, p3_params)).json()['RspCode'] == '00'
    deliver(pair)
    assert pair.pc.post('/payment/vnpay-ipn', json=signed(pair, p1_params)).json()['RspCode'] == '00'
    assert pair.pc.post('/payment/vnpay-ipn', json=signed(pair, p2_params)).json()['RspCode'] == '00'
    with Session(pair.pay) as db:
        payments = list(db.scalars(select(Payment).order_by(Payment.id)))
        assert len(payments) == 3
        assert payments[2].fulfillment_outcome == 'CONFIRMED'
        assert payments[0].reconciliation_detail['reference'] == str(payments[2].id)
        assert payments[1].reconciliation_detail['reference'] == str(payments[2].id)


def test_reconciliation_list_orders_by_opened_at_not_payment_created_at(pair):
    b1 = new_order(pair, ids=(1,))
    capture(pair, b1)
    deliver(pair)
    b2 = new_order(pair, ids=(2,))
    capture(pair, b2)
    deliver(pair)
    t_early = now() - timedelta(days=2)
    t_late = now() - timedelta(hours=1)
    with Session(pair.pay) as db, db.begin():
        p1, p2 = list(db.scalars(select(Payment).order_by(Payment.id)))
        service.open_case(db, p2.id, 'EVENT_BLOCKED')
        service.open_case(db, p1.id, 'EVENT_BLOCKED')
        p2.reconciliation_opened_at = t_early
        p1.reconciliation_opened_at = t_late
        id1, id2 = str(p1.id), str(p2.id)
    pair.state['permissions'] = ['reports.view']
    items = pair.pc.get('/admin/payment-reconciliation', headers=AUTH).json()['items']
    assert [item['id'] for item in items] == [id2, id1]
    assert items[0]['created_at'].startswith(t_early.date().isoformat())


def test_reconciliation_tick_is_no_op_write_when_open_case_unchanged(pair, monkeypatch):
    capture(pair, new_order(pair))
    def unavailable(*args): raise ConnectionError()
    relay_one(pair.pay, unavailable, max_attempts=1)
    clock = now() + timedelta(seconds=31)
    monkeypatch.setattr(reconcile, 'now', lambda: clock)
    assert reconcile.tick(pair.pay) == 1
    with Session(pair.pay) as db:
        before = db.scalar(select(Payment)).updated_at
        dirty_before = db.execute(text("SELECT count(*) FROM report_dirty")).scalar_one()
    clock = clock + timedelta(seconds=35)
    assert reconcile.tick(pair.pay) == 1
    with Session(pair.pay) as db:
        assert db.scalar(select(Payment)).updated_at == before
        assert db.execute(text("SELECT count(*) FROM report_dirty")).scalar_one() == dirty_before
