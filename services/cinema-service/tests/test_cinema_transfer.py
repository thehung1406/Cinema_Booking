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
            assert db.get(Showtime,45).sales_state == "CLOSED"
            assert db.execute(text('SELECT base_price FROM seat_types WHERE id=43')).scalar_one()==__import__('decimal').Decimal('12345.67')
            new=Theater(name='New',address='Test',city='Test'); db.add(new); db.commit()
            assert new.id>3000000
        with pytest.raises(ValueError): transfer(source,cinema_store,apply=True,frozen=True)
    finally:
        source.dispose()
        with root.begin() as conn: conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        root.dispose()


def test_bootstrap_keeps_sales_closed_until_inventory_is_verified(cinema_store):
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

    source_schema='cinema_bootstrap_'+uuid4().hex
    root=create_engine(os.environ['TEST_POSTGRES_URL'])
    with root.begin() as conn: conn.execute(text(f'CREATE SCHEMA "{source_schema}"'))
    source=create_engine(os.environ['TEST_POSTGRES_URL'],connect_args={'options':f'-csearch_path={source_schema}'})
    try:
        with source.begin() as conn:
            conn.execute(text("CREATE TABLE domain_ownership(domain text PRIMARY KEY,owner text); INSERT INTO domain_ownership VALUES ('cinema','maintenance')"))
        assert bootstrap(source,cinema_store,None)==2
        assert bootstrap(source,cinema_store,None)==2
        with Session(cinema_store) as db:
            assert db.get(Showtime,1).sales_state=='CLOSED'
            assert db.get(Showtime,2).sales_state=='CLOSED'
    finally:
        source.dispose()
        with root.begin() as conn: conn.execute(text(f'DROP SCHEMA "{source_schema}" CASCADE'))
        root.dispose()
