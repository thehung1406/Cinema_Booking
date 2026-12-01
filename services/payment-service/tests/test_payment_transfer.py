from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from uuid import uuid4
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import DBAPIError
from sqlmodel import Session
import pytest
from booking_service.models.payment_saga import PaymentReceipt
from booking_service.schemas.sales import SalesSnapshot
from payment_service.models import Checkout, Fulfillment, Payment, ProviderResult
from payment_service.migrate import transfer


@pytest.mark.parametrize("booking_store", ["booking_001"], indirect=True)
def test_real_legacy_boundary_upgrade_and_payment_copy_preserve_all_original_facts(booking_store, payment_store):
    stamp = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    pub = SalesSnapshot(
        showtime_id=1, sales_version=1, catalog_binding_id=uuid4(), film_id=2000001, format_id=2000002,
        film=dict(id=2000001, title="Only in Catalog", catalog_version=1, format_ids=[2000002], format_name="2D"),
        room=dict(id=2000003, theater_id=2000004, name="Only in Cinema", capacity=10, status="ACTIVE"),
        theater=dict(id=2000004, name="Independent theater", address="Test", city="Test"),
        show_date=date.today() + timedelta(days=5), start_time=time(18), end_time=time(20),
        status="ACTIVE", seat_count=2,
        seats=[dict(id=i, seat_name=f"A{i}", seat_type_id=100, seat_type="Standard", price="75000.00", status="ACTIVE") for i in [1, 2]],
    )
    bid = 1
    txn_no = uuid4().hex
    txn_ref = uuid4().hex
    with booking_store.begin() as conn:
        conn.execute(text("""
            INSERT INTO booking_sales_configurations(
                showtime_id, sales_version, digest, film_id, room_id, theater_id,
                show_date, start_time, end_time, status, snapshot, imported_at
            ) VALUES (1, 1, :digest, 2000001, 2000003, 2000004, :show_date, :start_time, :end_time, 'ACTIVE', CAST(:snapshot AS jsonb), :stamp)
        """), {
            "digest": pub.digest(), "show_date": pub.show_date, "start_time": pub.start_time,
            "end_time": pub.end_time, "snapshot": json.dumps(pub.model_dump(mode="json")), "stamp": stamp,
        })
        conn.execute(text("INSERT INTO booking_sales_gates(showtime_id, sales_version, epoch, action, is_open) VALUES (1, 1, 3, 'OPEN', true)"))
        for tbl in ("reservations", "bookings", "booking_details", "tickets", "seat_status", "payments"):
            conn.execute(text(f"ALTER TABLE {tbl} DISABLE TRIGGER USER"))
        conn.execute(text("INSERT INTO reservations(id,user_id,showtime_id,sales_version,seat_ids,status,expires_at,created_at) VALUES ('res-1',1,1,1,'[1,2]','CONFIRMED',:future,:stamp)"), {"future": future, "stamp": stamp})
        conn.execute(text("""
            INSERT INTO bookings(id,user_id,showtime_id,sales_version,catalog_film_snapshot,booking_date,total_amount,payment_method,payment_status,booking_status,created_at,expires_at,reservation_id,booking_version,currency)
            VALUES (1,1,1,1,'{"title":"Only in Catalog"}',:stamp,150000.00,'VNPAY','PAID','CONFIRMED',:stamp,:future,'res-1',1,'VND')
        """), {"stamp": stamp, "future": future})
        conn.execute(text("""
            INSERT INTO seat_status(seat_id,showtime_id,status,version,created_at,updated_at,sales_version,reservation_id)
            VALUES (1,1,'BOOKED',1,:stamp,:stamp,1,'res-1'),(2,1,'BOOKED',1,:stamp,:stamp,1,'res-1')
        """), {"stamp": stamp})
        conn.execute(text("INSERT INTO booking_details(id,booking_id,seat_id,price) VALUES (1,1,1,75000.00),(2,1,2,75000.00)"))
        conn.execute(text("""
            INSERT INTO tickets(id,booking_detail_id,ticket_code,status,issued_at)
            VALUES (1,1,'code-1','ISSUED',:stamp),(2,2,'code-2','ISSUED',:stamp)
        """), {"stamp": stamp})
        conn.execute(text("""
            INSERT INTO checkout_snapshots(booking_id,booking_version,reservation_id,amount,currency,deadline,digest,snapshot)
            VALUES (1,1,'res-1',150000.00,'VND',:future,:dig,'{}')
        """), {"future": future, "dig": "a" * 64})
        conn.execute(text("""
            INSERT INTO payments(id,booking_id,provider,payment_method,merchant_ref,transaction_ref,amount,currency,status,paid_at,created_at,updated_at,checkout_version)
            VALUES (1,1,'VNPAY','VNPAY',:mref,:tno,150000.00,'VND','PAID',:stamp,:stamp,:stamp,1)
        """), {"mref": txn_ref, "tno": txn_no, "stamp": stamp})
        for tbl in ("reservations", "bookings", "booking_details", "tickets", "seat_status", "payments"):
            conn.execute(text(f"ALTER TABLE {tbl} ENABLE TRIGGER USER"))
        conn.execute(text("SELECT setval(pg_get_serial_sequence('bookings','id'), 1, true)"))
        conn.execute(text("SELECT setval(pg_get_serial_sequence('tickets','id'), 2, true)"))
        conn.execute(text("SELECT setval(pg_get_serial_sequence('payments','id'), 1, true)"))

    command.upgrade(Config(str(Path(__file__).resolve().parents[2] / "booking-service/alembic.ini")), "head")
    with Session(booking_store) as db:
        assert db.get(PaymentReceipt, 1).outcome == "CONFIRMED"
    with pytest.raises(ValueError):
        transfer(booking_store, payment_store, apply=True, frozen=False)
    with pytest.raises(ValueError):
        transfer(booking_store, payment_store, apply=True, frozen=True)
    with booking_store.begin() as conn:
        conn.execute(text("UPDATE payment_ownership SET owner='maintenance'"))
        conn.execute(text("SELECT setval(pg_get_serial_sequence('payments','id'),3000000,true)"))
    result = transfer(booking_store, payment_store, apply=True, frozen=True)
    assert result["verified"] and result["copied"] and result["payments"] == 1
    assert transfer(booking_store, payment_store)["payment_sha256"] == result["payment_sha256"]
    assert not transfer(booking_store, payment_store, apply=True, frozen=True)["copied"]
    with Session(payment_store) as db:
        old = db.get(Payment, 1)
        assert old.status == "PAID" and old.transaction_ref == txn_no and old.merchant_ref == txn_ref and old.amount == Decimal("150000.00")
        assert db.get(Fulfillment, 1).outcome == "CONFIRMED"
        assert db.scalar(select(ProviderResult)).origin == "LEGACY_TRANSFER"
        assert db.get(Checkout, (bid, 1)).primary_payment_id == 1
        assert db.execute(text("SELECT nextval(pg_get_serial_sequence('payments','id'))")).scalar_one() > 3000000
    with payment_store.begin() as conn:
        conn.execute(text("UPDATE payments SET updated_at=updated_at+interval '1 second'"))
    with pytest.raises(ValueError):
        transfer(booking_store, payment_store, apply=True, frozen=True)


@pytest.mark.parametrize("payment_store", ["payment_004"], indirect=True)
def test_upgrade_payment_004_to_005_drops_reservation_id_and_preserves_data(payment_store):
    stamp = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
    future = stamp + timedelta(minutes=10)
    with payment_store.begin() as conn:
        conn.execute(text("""
            INSERT INTO payment_checkouts(
                booking_id, booking_version, reservation_id, user_id, amount, currency,
                deadline, digest, payment_method, booking_date, primary_payment_id
            ) VALUES (
                10, 1, 'old-res-id', 7, 150000.00, 'VND',
                :future, :digest, 'VNPAY', :stamp, NULL
            )
        """), {"future": future, "digest": "a" * 64, "stamp": stamp})
        conn.execute(text("""
            INSERT INTO payments(
                id, booking_id, provider, payment_method, merchant_ref, transaction_ref,
                amount, currency, status, paid_at, created_at, updated_at, checkout_version
            ) VALUES (
                20, 10, 'VNPAY', 'VNPAY', 'mref-upgrade', 'txn-upgrade',
                150000.00, 'VND', 'PAID', :stamp, :stamp, :stamp, 1
            )
        """), {"stamp": stamp})
        conn.execute(text("UPDATE payment_checkouts SET primary_payment_id = 20 WHERE booking_id = 10"))

    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")

    cols = {c["name"] for c in inspect(payment_store).get_columns("payment_checkouts")}
    assert "reservation_id" not in cols
    assert {"booking_id", "booking_version", "user_id", "amount", "currency", "deadline", "digest", "payment_method", "booking_date", "primary_payment_id"} == cols
    with Session(payment_store) as db:
        checkout = db.get(Checkout, (10, 1))
        assert checkout.amount == Decimal("150000.00") and checkout.primary_payment_id == 20
        assert db.get(Payment, 20).transaction_ref == "txn-upgrade"

    for sql in ("UPDATE payment_checkouts SET amount=1 WHERE booking_id=10", "DELETE FROM payment_checkouts WHERE booking_id=10"):
        with pytest.raises(DBAPIError):
            with payment_store.begin() as conn:
                conn.execute(text(sql))
