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
from booking_service.legacy_sales import SalesSnapshot
from payment_service.models import Payment
from payment_service.migrate import transfer


@pytest.mark.parametrize("booking_store", ["booking_001"], indirect=True)
def test_real_legacy_boundary_upgrade_and_payment_copy_preserve_all_original_facts(booking_store, payment_store):
    stamp = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    pub = SalesSnapshot(
        showtime_id=1, sales_version=1, film_id=2000001, format_id=2000002,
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

    command.upgrade(Config(str(Path(__file__).resolve().parents[2] / "booking-service/alembic.ini")), "booking_009")
    with Session(booking_store) as db:
        assert db.execute(text("SELECT outcome FROM booking_payment_receipts WHERE payment_id=1")).scalar_one() == "CONFIRMED"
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
        assert old.user_id == 1 and old.checkout_digest == "a" * 64
        assert old.fulfillment_outcome == "CONFIRMED" and old.reconciliation_status is None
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

    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "payment_005")

    cols = {c["name"] for c in inspect(payment_store).get_columns("payment_checkouts")}
    assert "reservation_id" not in cols
    assert {"booking_id", "booking_version", "user_id", "amount", "currency", "deadline", "digest", "payment_method", "booking_date", "primary_payment_id"} == cols
    with payment_store.connect() as conn:
        row = conn.execute(text("SELECT amount, primary_payment_id FROM payment_checkouts WHERE booking_id = 10 AND booking_version = 1")).mappings().one()
        assert row["amount"] == Decimal("150000.00") and row["primary_payment_id"] == 20
        assert conn.execute(text("SELECT transaction_ref FROM payments WHERE id = 20")).scalar_one() == "txn-upgrade"

    for sql in ("UPDATE payment_checkouts SET amount=1 WHERE booking_id=10", "DELETE FROM payment_checkouts WHERE booking_id=10"):
        with pytest.raises(DBAPIError):
            with payment_store.begin() as conn:
                conn.execute(text(sql))


@pytest.mark.parametrize("payment_store", ["payment_005"], indirect=True)
def test_upgrade_payment_005_to_006_consolidates_into_payments_and_preserves_all_data(payment_store):
    stamp = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
    opened_21 = stamp + timedelta(days=2)
    future = stamp + timedelta(minutes=10)
    digest = "a" * 64
    with payment_store.begin() as conn:
        for bid, uid in ((10, 7), (11, 8), (12, 9), (13, 10), (14, 11), (15, 12)):
            conn.execute(text("""
                INSERT INTO payment_checkouts(
                    booking_id, booking_version, user_id, amount, currency,
                    deadline, digest, payment_method, booking_date, primary_payment_id
                ) VALUES (
                    :bid, 1, :uid, 150000.00, 'VND',
                    :future, :digest, 'Online', :stamp, NULL
                )
            """), {"bid": bid, "uid": uid, "future": future, "digest": digest, "stamp": stamp})
        conn.execute(text("""
            INSERT INTO payments(
                id, booking_id, provider, payment_method, merchant_ref, transaction_ref,
                amount, currency, status, paid_at, created_at, updated_at, checkout_version
            ) VALUES
            (20, 10, 'VNPAY', 'VNPAY', 'mref-20', 'txn-20', 150000.00, 'VND', 'PAID', :stamp, :stamp, :stamp, 1),
            (21, 11, 'VNPAY', 'VNPAY', 'mref-21', 'txn-21', 150000.00, 'VND', 'PAID', :stamp, :stamp, :stamp, 1),
            (22, 12, 'VNPAY', 'VNPAY', 'mref-22', NULL, 150000.00, 'VND', 'PENDING', NULL, :stamp, :stamp, 1),
            (23, 14, 'VNPAY', 'VNPAY', 'mref-23', 'txn-23', 150000.00, 'VND', 'PAID', :stamp, :stamp, :stamp, 1),
            (24, 15, 'VNPAY', 'VNPAY', 'mref-24', NULL, 150000.00, 'VND', 'PAID', :stamp, :stamp, :stamp, 1)
        """), {"stamp": stamp})
        conn.execute(text("UPDATE payment_checkouts SET primary_payment_id = 20 WHERE booking_id = 10"))
        conn.execute(text("""
            INSERT INTO payment_fulfillments(payment_id, outcome, reason, updated_at) VALUES
            (20, 'CONFIRMED', 'TICKETS_ISSUED', :stamp),
            (21, 'REJECTED', 'AMOUNT_MISMATCH', :stamp),
            (23, 'CONFIRMED', 'TICKETS_ISSUED', :stamp),
            (24, 'REJECTED', 'PROVIDER_REFERENCE_CONFLICT', :stamp)
        """), {"stamp": stamp})
        conn.execute(text("""
            INSERT INTO provider_results(id, payment_id, amount, transaction_ref, response_code, transaction_status, success, origin, received_at) VALUES
            (:rid20, 20, 150000.00, 'txn-20', '00', '00', true, 'SIGNED_CALLBACK', :stamp),
            (:rid21, 21, 150000.01, 'txn-21', '00', '00', true, 'SIGNED_CALLBACK', :stamp),
            (:rid23a, 23, 150000.00, 'txn-23', '00', '00', true, 'SIGNED_CALLBACK', :stamp),
            (:rid23b, 23, 150000.00, 'extra-1', '00', '00', true, 'SIGNED_CALLBACK', :stamp1),
            (:rid23c, 23, 50000.00, 'extra-2', '00', '00', true, 'SIGNED_CALLBACK', :stamp2),
            (:rid24, 24, 150000.00, 'txn-20', '00', '00', true, 'SIGNED_CALLBACK', :stamp)
        """), {
            "rid20": "r" * 64, "rid21": "s" * 64,
            "rid23a": "t" * 64, "rid23b": "u" * 64, "rid23c": "v" * 64, "rid24": "w" * 64,
            "stamp": stamp, "stamp1": stamp + timedelta(seconds=10), "stamp2": stamp + timedelta(seconds=20),
        })
        conn.execute(text("""
            INSERT INTO payment_reconciliation(id, payment_id, reason, reference, status, detail, created_at, updated_at) VALUES
            ('case-20', 20, 'PAID_UNCONFIRMED', '', 'RESOLVED', CAST(:d20 AS json), :stamp, :stamp),
            ('case-21-blk', 21, 'EVENT_BLOCKED', '', 'OPEN', CAST(:d21_blk AS json), :opened_late, :opened_late),
            ('case-21-amt', 21, 'AMOUNT_MISMATCH', 'txn-21', 'OPEN', CAST(:d21_amt AS json), :opened_21, :opened_21),
            ('case-23-extra', 23, 'ADDITIONAL_COLLECTION', 'extra-2', 'OPEN', CAST(:d23 AS json), :stamp2, :stamp2),
            ('case-24-conf', 24, 'PROVIDER_REFERENCE_CONFLICT', 'txn-20', 'OPEN', '{}', :stamp, :stamp),
            ('case-24-extra', 24, 'ADDITIONAL_COLLECTION', 'extra-24', 'OPEN', CAST(:d24 AS json), :stamp, :stamp)
        """), {
            "d20": json.dumps({"note": "old", "auto_capture_retries": 2}),
            "d21_blk": json.dumps({"auto_capture_retries": 1}),
            "d21_amt": json.dumps({"expected": "150000.00", "collected": "150000.01"}),
            "d23": json.dumps({"amount": "50000.00"}),
            "d24": json.dumps({"amount": "150000.00"}),
            "stamp": stamp,
            "stamp2": stamp + timedelta(seconds=20),
            "opened_21": opened_21,
            "opened_late": stamp + timedelta(days=3),
        })
        conn.execute(text("""
            INSERT INTO message_replay_audits(id, record_id, actor, reason, created_at)
            VALUES ('audit-21', 'case-21-amt', 'user:1', 'old retry', :stamp)
        """), {"stamp": stamp})

    command.upgrade(Config(str(Path(__file__).resolve().parents[1] / "alembic.ini")), "head")

    tables = set(inspect(payment_store).get_table_names())
    assert "payments" in tables
    assert tables.isdisjoint({"payment_checkouts", "payment_fulfillments", "provider_results", "payment_reconciliation"})

    with Session(payment_store) as db:
        p20 = db.get(Payment, 20)
        assert (p20.user_id, p20.checkout_digest, p20.deadline, p20.booking_date, p20.payment_method) == (7, digest, future, stamp, "Online")
        assert (p20.fulfillment_outcome, p20.fulfillment_reason, p20.fulfillment_updated_at) == ("CONFIRMED", "TICKETS_ISSUED", stamp)
        assert (p20.reconciliation_status, p20.reconciliation_reason) == ("RESOLVED", "PAID_UNCONFIRMED")
        assert p20.reconciliation_detail == {"note": "old", "auto_capture_retries": 2}
        assert p20.reconciliation_opened_at == stamp

        p21 = db.get(Payment, 21)
        assert (p21.user_id, p21.checkout_digest, p21.payment_method) == (8, digest, "Online")
        assert (p21.fulfillment_outcome, p21.fulfillment_reason) == ("REJECTED", "AMOUNT_MISMATCH")
        assert (p21.reconciliation_status, p21.reconciliation_reason) == ("OPEN", "AMOUNT_MISMATCH")
        assert p21.reconciliation_opened_at == opened_21
        assert p21.reconciliation_detail["expected"] == "150000.00"
        assert p21.reconciliation_detail["collected"] == "150000.01"
        assert p21.reconciliation_detail["auto_capture_retries"] == 1
        assert p21.reconciliation_detail["reference"] == "txn-21"
        assert "EVENT_BLOCKED" in p21.reconciliation_detail["other_reasons"]

        p22 = db.get(Payment, 22)
        assert (p22.user_id, p22.checkout_digest, p22.payment_method) == (9, digest, "Online")
        assert p22.fulfillment_outcome is None and p22.reconciliation_status is None

        p23 = db.get(Payment, 23)
        assert p23.reconciliation_detail["extra_collections"] == [
            {"txn": "extra-1", "amount": "150000.00"},
            {"txn": "extra-2", "amount": "50000.00"},
        ]

        p24 = db.get(Payment, 24)
        assert p24.reconciliation_detail["conflict_reference"] == "txn-20"
        assert p24.reconciliation_detail["extra_collections"] == [
            {"txn": "extra-24", "amount": "150000.00"},
        ]

        audit_rec = db.execute(text("SELECT record_id FROM message_replay_audits WHERE id='audit-21'")).scalar_one()
        assert audit_rec == "21"

    for sql in (
        "UPDATE payments SET amount=1 WHERE id=20",
        "UPDATE payments SET user_id=99 WHERE id=20",
        f"UPDATE payments SET checkout_digest='{'b'*64}' WHERE id=20",
        "UPDATE payments SET status='FAILED' WHERE id=20",
        "DELETE FROM payments WHERE id=22",
    ):
        with pytest.raises(DBAPIError):
            with payment_store.begin() as conn:
                conn.execute(text(sql))

    with payment_store.begin() as conn:
        conn.execute(text("UPDATE payments SET fulfillment_outcome='CONFIRMED', reconciliation_status='RESOLVED' WHERE id=21"))


@pytest.mark.parametrize("booking_store", ["booking_001"], indirect=True)
def test_transfer_preserves_mixed_status_and_outcome_rows(booking_store, payment_store):
    stamp = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    pub = SalesSnapshot(
        showtime_id=1, sales_version=1, film_id=2000001, format_id=2000002,
        film=dict(id=2000001, title="Only in Catalog", catalog_version=1, format_ids=[2000002], format_name="2D"),
        room=dict(id=2000003, theater_id=2000004, name="Only in Cinema", capacity=10, status="ACTIVE"),
        theater=dict(id=2000004, name="Independent theater", address="Test", city="Test"),
        show_date=date.today() + timedelta(days=5), start_time=time(18), end_time=time(20),
        status="ACTIVE", seat_count=2,
        seats=[dict(id=i, seat_name=f"A{i}", seat_type_id=100, seat_type="Standard", price="75000.00", status="ACTIVE") for i in [1, 2]],
    )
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
        conn.execute(text("INSERT INTO booking_details(id,booking_id,seat_id,price) VALUES (1,1,1,75000.00),(2,1,2,75000.00)"))
        conn.execute(text("""
            INSERT INTO tickets(id,booking_detail_id,ticket_code,status,issued_at)
            VALUES (1,1,'code-1','ISSUED',:stamp),(2,2,'code-2','ISSUED',:stamp)
        """), {"stamp": stamp})
        conn.execute(text("INSERT INTO checkout_snapshots(booking_id,booking_version,reservation_id,amount,currency,deadline,digest,snapshot) VALUES (1,1,'res-1',150000.00,'VND',:future,:dig,'{}')"), {"future": future, "dig": "a" * 64})
        conn.execute(text("""
            INSERT INTO payments(id,booking_id,provider,payment_method,merchant_ref,transaction_ref,amount,currency,status,paid_at,created_at,updated_at,checkout_version) VALUES
            (1,1,'VNPAY','VNPAY','mref-1',NULL,150000.00,'VND','FAILED',NULL,:stamp,:stamp,1),
            (2,1,'VNPAY','VNPAY','mref-2','txn-2',150000.00,'VND','PAID',:stamp,:stamp,:stamp,1),
            (3,1,'VNPAY','VNPAY','mref-3','txn-3',150000.00,'VND','PAID',:stamp,:stamp,:stamp,1)
        """), {"stamp": stamp})
        for tbl in ("reservations", "bookings", "booking_details", "tickets", "seat_status", "payments"):
            conn.execute(text(f"ALTER TABLE {tbl} ENABLE TRIGGER USER"))

    command.upgrade(Config(str(Path(__file__).resolve().parents[2] / "booking-service/alembic.ini")), "booking_009")
    with booking_store.begin() as conn:
        conn.execute(text("UPDATE payment_ownership SET owner='maintenance'"))
        conn.execute(text("ALTER TABLE booking_payment_receipts DISABLE TRIGGER USER"))
        conn.execute(text("UPDATE booking_payment_receipts SET outcome='CONFIRMED', reason='TICKETS_ISSUED' WHERE payment_id=2"))
        conn.execute(text("UPDATE booking_payment_receipts SET outcome='REJECTED', reason='DUPLICATE_PAYMENT' WHERE payment_id=3"))
        conn.execute(text("ALTER TABLE booking_payment_receipts ENABLE TRIGGER USER"))

    result = transfer(booking_store, payment_store, apply=True, frozen=True)
    assert result["copied"] and result["payments"] == 3
    with Session(payment_store) as db:
        p1, p2, p3 = db.get(Payment, 1), db.get(Payment, 2), db.get(Payment, 3)
        assert p1.status == "FAILED" and p1.fulfillment_outcome is None and p1.reconciliation_status is None
        assert p2.status == "PAID" and p2.fulfillment_outcome == "CONFIRMED" and p2.reconciliation_status is None
        assert p3.status == "PAID" and p3.fulfillment_outcome == "REJECTED"
        assert (p3.reconciliation_status, p3.reconciliation_reason) == ("OPEN", "LEGACY_RECONCILIATION_REQUIRED")


def test_importer_uses_legacy_source_credential(monkeypatch, tmp_path):
    import httpx
    import sys
    from payment_service import migrate
    source_key = 'booking-source-' + 'x' * 32
    monkeypatch.setenv('PAYMENT_SOURCE_SERVICE_KEY', source_key)
    monkeypatch.setenv('PAYMENT_SOURCE_DATABASE_URL', 'sqlite://')
    manifest = tmp_path / 'copy.json'
    monkeypatch.setattr(sys, 'argv', ['migrate', '--manifest', str(manifest)])
    factory = httpx.Client
    def source(request):
        if request.url.path == '/internal/v1/migration/state' and request.url.host != 'payment-service':
            return httpx.Response(200 if request.headers['X-Service-Key'] == source_key else 403, json={'writes_enabled': False})
        return httpx.Response(200, json={'writes_enabled': False})
    monkeypatch.setattr(migrate.httpx, 'Client', lambda **kw: factory(transport=httpx.MockTransport(source), **kw))
    monkeypatch.setattr(migrate, 'transfer', lambda *a, **kw: {'verified': kw['frozen']})
    migrate.main()
    assert json.loads(manifest.read_text()) == {'verified': True}
