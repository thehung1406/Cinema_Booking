import os
from pathlib import Path
from uuid import uuid4
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine,text,select
from sqlalchemy.engine import make_url
from sqlmodel import Session
from booking_service.migrate import transfer
from booking_service.models import Booking,Ticket
from booking_service import bookings,reservations,payment_saga
from booking_service.checkout import require_checkout
from test_four_table_runtime import capture
from test_booking import ready,request


@pytest.fixture
def destination(monkeypatch):
    url=make_url(os.environ['BOOKING_DATABASE_URL'])
    schema='booking_copy_'+uuid4().hex
    root=create_engine(url)
    with root.begin() as conn: conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    scoped=url.update_query_dict({'options':f'-csearch_path={schema},public'})
    monkeypatch.setenv('BOOKING_DATABASE_URL',scoped.render_as_string(hide_password=False))
    target=create_engine(scoped)
    try:
        command.upgrade(Config(str(Path(__file__).resolve().parents[1]/'alembic.ini')),'head')
        yield target
    finally:
        target.dispose()
        with root.begin() as conn: conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        root.dispose()


@pytest.mark.parametrize('revoked',[False,True])
def test_actual_source_copy_preserves_history_checkout_deadline_and_message_identity(ready,destination,revoked):
    with Session(ready) as db:
        reservations.hold(db,1,[1,2],1)
        bid=bookings.create(db,request(),1,'copy')['bookingId']
        digest=require_checkout(db,db.get(Booking,bid)).digest
        payment_saga.receive(db,capture(bid,require_checkout(db,db.get(Booking,bid))))
        db.commit()
        if revoked:
            for ticket in db.scalars(select(Ticket)): ticket.status='CANCELLED'
            db.commit()
    with pytest.raises(ValueError,match='Freeze'): transfer(ready,destination,apply=True)
    first=transfer(ready,destination,apply=True,frozen=True)
    assert first['verified'] and first['copied']
    with destination.begin() as conn:
        conn.execute(text("SELECT setval(pg_get_serial_sequence('bookings','id'),3000000,true)"))
    assert transfer(ready,destination,apply=True,frozen=True)['copied'] is False
    with destination.begin() as conn:
        assert conn.execute(text("SELECT nextval(pg_get_serial_sequence('bookings','id'))")).scalar_one()==3000001
    with Session(destination) as db:
        order=db.get(Booking,bid)
        assert order.checkout_digest==digest and order.accepted_payment_id==11
        assert len(list(db.scalars(select(Ticket).where(Ticket.status==('CANCELLED' if revoked else 'ISSUED')))))==2
    with destination.begin() as conn:
        conn.execute(text("UPDATE outbox_events SET status='PUBLISHED' WHERE event_type='CheckoutCreated.v1'"))
    with pytest.raises(ValueError,match='refusing overwrite'): transfer(ready,destination,apply=True,frozen=True)
