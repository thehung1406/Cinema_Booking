from datetime import date, datetime, timezone
import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine,text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from cinema_platform.reporting import Fact
from reporting_service.config import SOURCES
from reporting_service.main import Filters
from reporting_service.models import SourceState
from reporting_service.projection import apply
from reporting_service.reports import report


@pytest.fixture
def report_db(monkeypatch):
    url=os.environ.get('REPORTING_DATABASE_URL','')
    if 'test' not in url: pytest.skip('Isolated Reporting PostgreSQL required')
    root=create_engine(url); schema='live_reporting_'+uuid4().hex
    with root.begin() as conn: conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    scoped=make_url(url).update_query_dict({'options':f'-csearch_path={schema},public'})
    monkeypatch.setenv('REPORTING_DATABASE_URL',scoped.render_as_string(hide_password=False))
    engine=create_engine(scoped)
    try:
        command.upgrade(Config(str(Path(__file__).resolve().parents[2]/'services/reporting-service/alembic.ini')),'head')
        yield engine
    finally:
        engine.dispose()
        with root.begin() as conn: conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        root.dispose()


@pytest.mark.parametrize('current_film',[101,202])
def test_report_uses_cinema_capacity_and_independent_booking_history(report_db,current_film):
    stamp=datetime.now(timezone.utc); generations={s:uuid4() for s in SOURCES}
    with Session(report_db) as db:
        def put(source,kind,key,payload):
            apply(db,Fact(source=source,generation=generations[source],kind=kind,key=str(key),version=1,
                          changed_at=stamp,deleted=False,payload=payload))
        put('cinema','config',10,dict(showtime_id=10,film_id=current_film,theater_id=301,show_date='2026-11-02',
            status='ACTIVE',is_current=True,is_open=True,active_seat_ids=[1,2]))
        put('booking','config','10:1',dict(showtime_id=10,film_id=101,theater_id=301,show_date='2026-11-02',
            sales_version=1,status='ACTIVE',is_current=True,active_seat_ids=[1,2,3,4]))
        put('booking','booking',1,dict(id=1,showtime_id=10,film_id=101,theater_id=301,show_date='2026-11-02',
            total_amount='185000.00',booking_status='CONFIRMED',payment_status='PAID',accepted_payment_id=1,
            accepted_checkout_version=1,film_title='Historical film',seats=[dict(seat_id=1,valid_ticket=True)]))
        put('booking','booked_seats',10,dict(showtime_id=10,seat_ids=[1]))
        for pid in (1,2):
            put('payment','payment',pid,dict(id=pid,booking_id=1,checkout_version=1,amount='185000.00',currency='VND',status='PAID'))
        for source in SOURCES:
            state=db.get(SourceState,source)
            if state is None:
                state=SourceState(source=source,generation=str(generations[source])); db.add(state)
            state.bootstrapped=True; state.verified_at=stamp; state.snapshot_at=stamp
        db.commit()
        result=report(db,Filters(start_date=date(2026,11,2),end_date=date(2026,11,2),film_id=101))
        assert result['revenue']==185000
        assert result['booking_count']==1 and result['ticket_count']==1
        assert result['seat_slots']==(2 if current_film==101 else 0)
        assert result['occupied_seats']==(1 if current_film==101 else 0)
