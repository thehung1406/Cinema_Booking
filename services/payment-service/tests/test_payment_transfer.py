from pathlib import Path
from decimal import Decimal
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text,select,func
from sqlmodel import Session
from cinema_platform.reporting_retention_v1 import drop_source_indexes
import pytest
from booking_service import reservations,bookings
from booking_service.models import Booking,Payment as OldPayment
from booking_service.payment_repo import PaymentRepository
from booking_service.payments import PaymentService
from booking_service.models.payment_saga import PaymentReceipt
from test_booking import request,params
from payment_service.models import Payment,Checkout,Fulfillment,ProviderResult
from payment_service.migrate import transfer


def test_real_legacy_boundary_upgrade_and_payment_copy_preserve_all_original_facts(ready,payment_store):
    with Session(ready) as db:
        rid=reservations.hold(db,1,[1,2],1)[0]['reservation_id']
        bid=bookings.create(db,request(reservation=rid),1,'copy-legacy')['bookingId']
        payment=PaymentRepository.create_attempt(db,db.get(Booking,bid)); body=params(payment); db.commit()
        assert PaymentService.confirm_vnpay_payment(db,bid,'00',body)['status']=='success'
    # Recreate the exact pre-boundary state, then run the actual new migration
    # against issued historical tickets rather than manually inventing receipts.
    with ready.begin() as conn:
        # Reconstruct booking_001 before exercising the actual later migrations.
        drop_source_indexes(Operations(MigrationContext.configure(conn)))
        conn.execute(text('DROP INDEX ix_reporting_unpublished_facts'))
        conn.execute(text('ALTER TABLE outbox_events DROP COLUMN lease_token, DROP COLUMN lease_until'))
        conn.execute(text('DROP VIEW reporting_export; DROP TABLE report_snapshot_rows,report_snapshots,report_source_facts,report_dirty,report_source_state;'))
        names=conn.execute(text("SELECT proname FROM pg_proc WHERE pronamespace=current_schema()::regnamespace AND proname LIKE 'report_touch%'" )).scalars().all()
        for name in names:conn.execute(text(f'DROP FUNCTION {name}() CASCADE' if name!='report_touch' else 'DROP FUNCTION report_touch(text,text) CASCADE'))
        conn.execute(text("""
            DROP TRIGGER IF EXISTS validate_booking_seat ON tickets;
            DROP TRIGGER IF EXISTS validate_ticket ON tickets;
            DROP TRIGGER IF EXISTS ticket_snapshot_immutable ON tickets;
            DROP TRIGGER IF EXISTS ticket_reservation ON tickets;
            DROP TRIGGER IF EXISTS reporting_dirty ON tickets;
            DROP FUNCTION IF EXISTS ticket_reservation_guard();
            CREATE TABLE booking_details (
                id SERIAL PRIMARY KEY,
                booking_id INTEGER NOT NULL REFERENCES bookings(id) ON DELETE RESTRICT,
                seat_id INTEGER NOT NULL,
                price NUMERIC(12, 2) NOT NULL,
                CONSTRAINT uq_booking_detail_seat UNIQUE (booking_id, seat_id),
                CONSTRAINT ck_booking_detail_price CHECK (price >= 0)
            );
            INSERT INTO booking_details(booking_id, seat_id, price)
            SELECT booking_id, seat_id, price FROM tickets ORDER BY id;
            ALTER TABLE tickets ADD COLUMN booking_detail_id INTEGER;
            UPDATE tickets t SET booking_detail_id = d.id
            FROM booking_details d WHERE d.booking_id = t.booking_id AND d.seat_id = t.seat_id;
            ALTER TABLE tickets
                ALTER COLUMN booking_detail_id SET NOT NULL,
                ALTER COLUMN ticket_code SET NOT NULL,
                ALTER COLUMN issued_at SET NOT NULL,
                ADD CONSTRAINT tickets_booking_detail_id_key UNIQUE (booking_detail_id),
                ADD CONSTRAINT tickets_booking_detail_id_fkey FOREIGN KEY (booking_detail_id) REFERENCES booking_details(id) ON DELETE RESTRICT,
                DROP CONSTRAINT uq_ticket_booking_seat,
                DROP CONSTRAINT ck_ticket_price,
                DROP CONSTRAINT ck_ticket_issued_code,
                DROP CONSTRAINT tickets_booking_id_fkey,
                DROP CONSTRAINT ck_ticket_status,
                ADD CONSTRAINT ck_ticket_status CHECK (status IN ('ISSUED','USED','CANCELLED')),
                DROP COLUMN booking_id,
                DROP COLUMN seat_id,
                DROP COLUMN price;
            DROP INDEX IF EXISTS ix_tickets_booking_id;
            DROP INDEX IF EXISTS ix_tickets_seat_id;
        """))
        conn.execute(text('DROP FUNCTION legacy_payment_write_guard() CASCADE; DROP FUNCTION payment_receipt_immutable() CASCADE; DROP TABLE booking_payment_receipts; DROP TABLE payment_ownership;'))
        conn.execute(text("UPDATE alembic_version SET version_num='booking_001'"))
    command.upgrade(Config(str(Path(__file__).resolve().parents[2]/'booking-service/alembic.ini')),'head')
    with Session(ready) as db: assert db.get(PaymentReceipt,1).outcome=='CONFIRMED'
    with pytest.raises(ValueError): transfer(ready,payment_store,apply=True,frozen=False)
    with pytest.raises(ValueError): transfer(ready,payment_store,apply=True,frozen=True)
    with ready.begin() as conn:
        conn.execute(text("UPDATE payment_ownership SET owner='maintenance'"))
        conn.execute(text("SELECT setval(pg_get_serial_sequence('payments','id'),3000000,true)"))
    result=transfer(ready,payment_store,apply=True,frozen=True)
    assert result['verified'] and result['copied'] and result['payments']==1
    assert transfer(ready,payment_store)['payment_sha256']==result['payment_sha256']
    assert not transfer(ready,payment_store,apply=True,frozen=True)['copied']
    with Session(payment_store) as db:
        old=db.get(Payment,1)
        assert old.status=='PAID' and old.transaction_ref==body['vnp_TransactionNo'] and old.merchant_ref==body['vnp_TxnRef'] and old.amount==Decimal('150000.00')
        assert db.get(Fulfillment,1).outcome=='CONFIRMED'
        assert db.scalar(select(ProviderResult)).origin=='LEGACY_TRANSFER'
        assert db.get(Checkout,(bid,1)).primary_payment_id==1
        assert db.execute(text("SELECT nextval(pg_get_serial_sequence('payments','id'))")).scalar_one()>3000000
    with payment_store.begin() as conn: conn.execute(text("UPDATE payments SET updated_at=updated_at+interval '1 second'"))
    with pytest.raises(ValueError): transfer(ready,payment_store,apply=True,frozen=True)
