from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from sqlalchemy import func, select
from sqlmodel import Session

from cinema_platform.events import OutboxRecord
from payment_service import clients, service
from payment_service.models import Payment
from test_saga import new_order, pair, signed, start


def test_concurrent_attempt_creates_single_pending_payment(pair):
    bid = new_order(pair)
    fact = clients.checkout(bid)
    barrier = Barrier(2)

    def run_attempt():
        with Session(pair.pay) as db:
            barrier.wait(timeout=5)
            payment = service.attempt(db, fact, 1)
            return payment.id, payment.merchant_ref

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_attempt)
        f2 = pool.submit(run_attempt)
        r1 = f1.result(timeout=15)
        r2 = f2.result(timeout=15)

    assert r1 == r2
    with Session(pair.pay) as db:
        payments = list(db.scalars(select(Payment).where(Payment.booking_id == bid)))
        assert len(payments) == 1
        assert payments[0].status == "PENDING"


def test_concurrent_ipn_and_return_enqueue_single_capture_without_500(pair):
    bid = new_order(pair)
    params = signed(pair, start(pair, bid))
    barrier = Barrier(2)

    def run_callback():
        with Session(pair.pay) as db:
            barrier.wait(timeout=5)
            payment, duplicate, mismatch = service.record(db, params)
            db.commit()
            return payment.id, duplicate, mismatch

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_callback)
        f2 = pool.submit(run_callback)
        r1 = f1.result(timeout=15)
        r2 = f2.result(timeout=15)

    assert r1[0] == r2[0]
    assert sorted([r1[1], r2[1]]) == [False, True]
    assert not r1[2] and not r2[2]

    with Session(pair.pay) as db:
        payment = db.get(Payment, r1[0])
        assert payment.status == "PAID"
        captures = db.scalar(
            select(func.count())
            .select_from(OutboxRecord)
            .where(OutboxRecord.event_type == "PaymentCaptured.v1")
        )
        assert captures == 1


def test_concurrent_two_paid_payments_open_duplicate_payment_case(pair):
    bid = new_order(pair)
    p1_url = start(pair, bid)
    # Mark first attempt FAILED so a second PENDING attempt can be created for the same booking.
    failed = signed(pair, p1_url, vnp_ResponseCode="24", vnp_TransactionStatus="02", vnp_TransactionNo="0")
    with Session(pair.pay) as db:
        service.record(db, failed)
        db.commit()

    p2_url = start(pair, bid)
    assert p1_url["vnp_TxnRef"] != p2_url["vnp_TxnRef"]
    cb1 = signed(pair, p1_url)
    cb2 = signed(pair, p2_url)
    barrier = Barrier(2)

    def run_capture(body):
        with Session(pair.pay) as db:
            barrier.wait(timeout=5)
            payment, duplicate, _ = service.record(db, body)
            db.commit()
            return payment.id, duplicate

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(run_capture, cb1)
        f2 = pool.submit(run_capture, cb2)
        f1.result(timeout=15)
        f2.result(timeout=15)

    with Session(pair.pay) as db:
        payments = list(db.scalars(select(Payment).where(Payment.booking_id == bid).order_by(Payment.id)))
        assert len(payments) == 2
        assert all(p.status == "PAID" for p in payments)
        dup_cases = [p for p in payments if p.reconciliation_status == "OPEN" and p.reconciliation_reason == "DUPLICATE_PAYMENT"]
        assert len(dup_cases) == 1
