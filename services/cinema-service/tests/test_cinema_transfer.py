import os
import json
from datetime import date, datetime, time, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import MetaData, Table, create_engine, text
from sqlalchemy.orm import Session

from cinema_service import service
from cinema_service.clients import Clients
from cinema_service.config import Settings
from cinema_service.migrate import TABLES, bootstrap, sequence_value, transfer
from cinema_service.models import CinemaRoom, Showtime, Theater


def test_frozen_copy_verifies_all_five_tables_preserves_ids_snapshots_and_sequence_highwater(cinema_store):
    root=create_engine(os.environ['TEST_POSTGRES_URL']); schema='cinema_copy_'+uuid4().hex
    with root.begin() as conn: conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    source=create_engine(os.environ['TEST_POSTGRES_URL'],connect_args={'options':f'-csearch_path={schema}'})
    try:
        metadata=MetaData()
        for name in TABLES: Table(name,metadata,autoload_with=root,resolve_fks=False)
        metadata.create_all(source)
        legacy_types = [
            None, '\t\x1c\u3000', '\u00a0laser\u2009', 'LaSeR', '\r\n VIP\t', '\n' + 'x' * 30 + '\u202f',
        ]
        fact=dict(id=88,title='Snapshot',catalog_version=1,format_ids=[77],format_name='2D')
        with cinema_store.begin() as conn:
            vip_id = conn.execute(text("INSERT INTO room_types (code, name) VALUES ('vip', 'VIP Screen') RETURNING id")).scalar_one()
        with source.begin() as conn:
            conn.execute(metadata.tables['theaters'].insert().values(id=41,name='Theater',address='Test',city='Test'))
            conn.execute(metadata.tables['cinema_rooms'].insert(), [
                dict(id=room_id, theater_id=41, name=f'Room {room_id}', capacity=10, status='ACTIVE', room_type=code)
                for room_id, code in enumerate(legacy_types, start=42)
            ])
            conn.execute(metadata.tables['seat_types'].insert().values(id=43,room_id=42,name='Standard',base_price='12345.67'))
            conn.execute(metadata.tables['seats'].insert().values(id=44,room_id=42,seat_type_id=43,seat_name='A1',status='ACTIVE'))
            conn.execute(metadata.tables['showtimes'].insert().values(id=45,room_id=42,film_id=88,format_id=77,
                show_date=date.today()+timedelta(days=5),start_time=time(18),end_time=time(20),status='ACTIVE',catalog_binding_id=str(uuid4()),catalog_film_snapshot=fact))
            for name in TABLES: conn.execute(text("SELECT setval(pg_get_serial_sequence(:name,'id'),3000000,true)"),{'name':name})
        with pytest.raises(ValueError): transfer(source,cinema_store,apply=True)
        result=transfer(source,cinema_store,apply=True,frozen=True)
        assert result['verified'] and result['copied'] and set(result['tables'])==set(TABLES)
        assert transfer(source,cinema_store)['verified']
        assert not transfer(source,cinema_store,apply=True,frozen=True)['copied']
        with cinema_store.begin() as conn:
            conn.execute(text("UPDATE cinema_rooms SET room_type_id = (SELECT id FROM room_types WHERE code = 'IMAX') WHERE id = 46"))
        with pytest.raises(ValueError, match='Cinema checksums differ'):
            transfer(source, cinema_store)
        with cinema_store.begin() as conn:
            conn.execute(text('UPDATE cinema_rooms SET room_type_id = :id WHERE id = 46'), {'id': vip_id})
        with source.connect() as conn:
            assert conn.execute(text('SELECT room_type FROM cinema_rooms ORDER BY id')).scalars().all() == legacy_types
        with cinema_store.connect() as conn:
            assert all(sequence_value(conn, name) >= 3000000 for name in TABLES)
            assert conn.execute(text("SELECT count(*) FROM room_types WHERE code = 'LASER'")).scalar_one() == 1
            assert conn.execute(text("SELECT name FROM room_types WHERE id = :id"), {'id': vip_id}).scalar_one() == 'VIP Screen'
        with Session(cinema_store) as db:
            assert [db.get(CinemaRoom, room_id).room_type for room_id in range(42, 48)] == [
                '2D', '2D', 'LASER', 'LASER', 'vip', 'X' * 30,
            ]
            assert db.get(CinemaRoom, 46).room_type_id == vip_id
            assert db.get(Showtime,45).catalog_film_snapshot==fact
            assert db.get(Showtime, 45).sales_acknowledged is False
            assert db.execute(text('SELECT base_price FROM seat_types WHERE id=43')).scalar_one()==__import__('decimal').Decimal('12345.67')
            new=Theater(name='New',address='Test',city='Test'); db.add(new); db.commit()
            assert new.id>3000000
        with pytest.raises(ValueError): transfer(source,cinema_store,apply=True,frozen=True)
    finally:
        source.dispose()
        with root.begin() as conn: conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        root.dispose()


@pytest.mark.parametrize("expires_before_retry", [False, True])
def test_bootstrap_resumes_a_lost_open_response_and_publishes_historical_showtimes(
    cinema_store, monkeypatch, expires_before_retry,
):
    with cinema_store.begin() as connection:
        connection.execute(text("""
            INSERT INTO theaters (id, name, address, city) VALUES (1, 'Cinema', 'Address', 'City');
            INSERT INTO cinema_rooms (id, theater_id, name, capacity, room_type_id, status)
            SELECT 1, 1, 'Room 1', 10, id, 'ACTIVE' FROM room_types WHERE code = '2D';
            INSERT INTO seat_types (id, room_id, name, base_price) VALUES (1, 1, 'Standard', 85000);
            INSERT INTO seats (id, room_id, seat_type_id, seat_name, status) VALUES (1, 1, 1, 'A1', 'ACTIVE');
            INSERT INTO showtimes (id, film_id, room_id, format_id, show_date, start_time, end_time, status,
                                   catalog_film_snapshot, deleted_at)
            VALUES (1, 1, 1, 1, CURRENT_DATE + 5, '18:00', '20:00', 'ACTIVE',
                    '{"id": 1, "title": "Film", "catalog_version": 1, "format_ids": [1], "format_name": "2D"}', NULL),
                   (2, 1, 1, 1, CURRENT_DATE - 5, '18:00', '20:00', 'CANCELLED',
                    '{"id": 1, "title": "Film", "catalog_version": 1, "format_ids": [1], "format_name": "2D"}', NOW());
        """))

    source_schema = f"cinema_bootstrap_{uuid4().hex}"
    root = create_engine(os.environ["TEST_POSTGRES_URL"])
    with root.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{source_schema}"'))
    source = create_engine(os.environ["TEST_POSTGRES_URL"], connect_args={"options": f"-csearch_path={source_schema}"})
    try:
        with source.begin() as connection:
            connection.execute(text("""
                CREATE TABLE domain_ownership (domain text, owner text);
                INSERT INTO domain_ownership VALUES ('cinema', 'maintenance');
                CREATE TABLE bookings (booking_status text, expires_at timestamptz, booking_date timestamptz, sales_version int);
                INSERT INTO bookings VALUES ('CONFIRMED', NULL, NOW(), NULL);
                CREATE TABLE seat_status (status text, hold_expired_at timestamptz, sales_version int, hold_by_user_id int);
                INSERT INTO seat_status VALUES ('BOOKED', NULL, NULL, NULL);
            """))

        configs = {}
        imports = []
        opens = []

        def booking(request):
            show_id, action = request.url.path.split("/")[-2:]
            current = configs.setdefault(show_id, {"epoch": 0, "sales_version": None, "digest": None, "is_open": False})
            if action == "state":
                return httpx.Response(200, json={
                    **current, "live_holds": 0, "pending_bookings": 0, "bookings": 0,
                    "seat_references": 0, "booked_seat_ids": [],
                })
            body = json.loads(request.content)
            epoch = body["epoch"]
            assert epoch > current["epoch"]
            if action == "close":
                current.update(epoch=epoch, is_open=False)
            elif action == "import":
                assert not current["is_open"]
                snapshot = body["snapshot"]
                current.update(epoch=epoch, sales_version=snapshot["sales_version"], digest=body["digest"])
                imports.append((int(show_id), snapshot["status"]))
                return httpx.Response(200, json={**current, "showtime_id": int(show_id), "acknowledged": True})
            elif action == "open":
                assert body["sales_version"] == current["sales_version"]
                assert body["digest"] == current["digest"]
                current.update(epoch=epoch, is_open=True)
                opens.append((body["sales_version"], body["digest"]))
                if len(opens) == 1:
                    raise httpx.ReadTimeout("Lost open acknowledgement", request=request)
            else:
                raise AssertionError(f"Unexpected Booking action {action}")
            return httpx.Response(200, json=current)

        with httpx.Client(transport=httpx.MockTransport(booking)) as http:
            clients = Clients(Settings(service_key="k" * 32), http)
            with pytest.raises(ValueError, match="Bootstrap publication incomplete for showtime 1"):
                bootstrap(source, cinema_store, clients)
            if expires_before_retry:
                monkeypatch.setattr(service, "local_now", lambda: datetime.now() + timedelta(days=6))
            assert bootstrap(source, cinema_store, clients) == 2
            assert bootstrap(source, cinema_store, clients) == 2

        assert imports == [(1, "ACTIVE"), (2, "CANCELLED")]
        assert len(opens) == (1 if expires_before_retry else 2)
        assert all(opened == opens[0] for opened in opens)
        assert configs["1"]["is_open"] is not expires_before_retry
        with Session(cinema_store) as db:
            upcoming, historical = db.get(Showtime, 1), db.get(Showtime, 2)
            expected_state = "CLOSED" if expires_before_retry else "OPEN"
            assert (upcoming.sales_version, upcoming.sales_acknowledged, upcoming.sales_state) == (1, True, expected_state)
            assert (historical.sales_version, historical.sales_acknowledged, historical.sales_state) == (1, True, "CLOSED")
        with source.connect() as connection:
            assert connection.scalar(text("SELECT sales_version FROM bookings")) == 1
            assert connection.scalar(text("SELECT sales_version FROM seat_status")) == 1
    finally:
        source.dispose()
        with root.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{source_schema}" CASCADE'))
        root.dispose()
