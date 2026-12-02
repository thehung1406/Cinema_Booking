from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from cinema_platform.auth import hash_service_key
from cinema_service.config import Settings
from cinema_service.main import create_app
from cinema_service.models import Showtime
from test_cinema_protocol import seed


@pytest.fixture
def sales_client(cinema_store):
    seed(cinema_store)
    keys = {name: name + '-test-' + 'x' * 32 for name in ('booking', 'ai', 'catalog')}
    settings = Settings(caller_key_hashes={name: hash_service_key(key) for name, key in keys.items()})
    def no_remote(request):
        pytest.fail(f'Sales read called remote service: {request.url}')
    app = create_app(settings, engine=cinema_store, read_transport=httpx.MockTransport(no_remote))
    with TestClient(app) as client:
        yield client, keys


def test_detail_is_authoritative_without_booking_call(sales_client, cinema_store):
    client, keys = sales_client
    response = client.get('/internal/v1/sales/1', headers={'X-Service-Key': keys['booking']})
    assert response.status_code == 200
    data = response.json()
    assert data['film']['title'] == 'Independent film'
    assert data['theater']['name'] == 'Test cinema'
    assert data['room']['name'] == 'Room'
    assert data['seats'][0]['price'] == '75000.00'
    assert data['is_open'] is False
    assert 'sales_version' not in data
    with Session(cinema_store) as db:
        show = db.get(Showtime, 1)
        show.sales_state = 'OPEN'
        db.commit()
    assert client.get('/internal/v1/sales/1', headers={'X-Service-Key': keys['ai']}).json()['is_open'] is True


def test_sales_read_enforces_caller_and_hides_deleted(sales_client, cinema_store):
    client, keys = sales_client
    assert client.get('/internal/v1/sales/1').status_code == 401
    assert client.get('/internal/v1/sales/1', headers={'X-Service-Key': keys['catalog']}).status_code == 403
    assert client.get('/internal/v1/sales/999', headers={'X-Service-Key': keys['booking']}).status_code == 404
    with Session(cinema_store) as db:
        from cinema_service.models import utcnow
        db.get(Showtime, 1).deleted_at = utcnow()
        db.commit()
    assert client.get('/internal/v1/sales/1', headers={'X-Service-Key': keys['booking']}).status_code == 404


def test_list_filters_and_pages_in_showtime_order(sales_client, cinema_store):
    client, keys = sales_client
    with Session(cinema_store) as db:
        first = db.get(Showtime, 1)
        first.sales_state = 'OPEN'
        db.add(Showtime(film_id=first.film_id, format_id=first.format_id, room_id=first.room_id,
                        show_date=first.show_date + timedelta(days=1), start_time=first.start_time,
                        end_time=first.end_time, catalog_film_snapshot=first.catalog_film_snapshot,
                        sales_state='OPEN'))
        db.commit()
    headers = {'X-Service-Key': keys['ai']}
    first = client.get('/internal/v1/sales', params={'limit': 1}, headers=headers).json()
    assert [item['showtime_id'] for item in first['items']] == [1]
    assert first['has_more'] is True and first['next_offset'] == 1
    second = client.get('/internal/v1/sales', params={'offset': 1, 'limit': 1}, headers=headers).json()
    assert [item['showtime_id'] for item in second['items']] == [2]
    assert second['has_more'] is False and second['next_offset'] is None
    assert client.get('/internal/v1/sales', params={'film_id': 999}, headers=headers).json()['items'] == []


def test_digest_ignores_open_state_and_normalizes_prices():
    from cinema_service.contracts import SalesRead
    from datetime import date
    payload = dict(showtime_id=1, film_id=1, format_id=2,
                   film={'id': 1, 'catalog_version': 1, 'format_ids': [2], 'format_name': '2D'},
                   room=dict(id=1, theater_id=1, name='Room', capacity=2, status='ACTIVE'),
                   theater=dict(id=1, name='Cinema', address='Address', city='City'),
                   show_date=date.today(), start_time='18:00', end_time='20:00', status='ACTIVE',
                   seat_count=1, seats=[dict(id=1, seat_name='A1', seat_type_id=1, seat_type='Standard',
                                            price='75000', status='ACTIVE')], is_open=False)
    before = SalesRead.model_validate(payload)
    payload['is_open'] = True
    payload['seats'][0]['price'] = '75000.00'
    assert before.digest() == SalesRead.model_validate(payload).digest()


def test_detail_waits_for_room_mutation_before_reading_price(cinema_store):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from sqlalchemy import text
    from cinema_service import service
    from cinema_service.models import SeatType
    seed(cinema_store)
    started = Event()
    def read():
        with Session(cinema_store) as db:
            started.set()
            return service.read_sales(db, 1)
    with ThreadPoolExecutor(max_workers=1) as pool, Session(cinema_store) as writer:
        writer.execute(text('SELECT pg_advisory_xact_lock(7811,1)'))
        writer.get(SeatType, 1).base_price = 90000
        writer.flush()
        reader = pool.submit(read)
        assert started.wait(5)
        try:
            reader.result(timeout=0.2)
            pytest.fail('Read bypassed the room mutation lock')
        except TimeoutError:
            pass
        writer.commit()
        assert str(reader.result(timeout=5).seats[0].price) == '90000.00'


@pytest.mark.parametrize('change',['film','theater','date','evening','after','before'])
def test_list_rechecks_filters_after_concurrent_schedule_edit(cinema_store,monkeypatch,change):
    from cinema_service import service
    from cinema_service.models import CinemaRoom,Theater
    from datetime import time
    seed(cinema_store)
    with Session(cinema_store) as db:
        show=db.get(Showtime,1);show.sales_state='OPEN'
        day=show.show_date;db.commit()
    original=service.read_sales
    def moved(db,identifier):
        with Session(cinema_store) as writer:
            show=writer.get(Showtime,1)
            if change=='film':
                show.film_id=999;show.catalog_film_snapshot={**show.catalog_film_snapshot,'id':999}
            elif change=='theater':
                writer.add(Theater(id=2,name='Other',address='Test',city='Test'));writer.flush()
                writer.get(CinemaRoom,1).theater_id=2
            elif change=='date': show.show_date=day+timedelta(days=1)
            else:
                show.start_time=time(20) if change=='before' else time(16)
                show.end_time=time(23)
            writer.commit()
        return original(db,identifier)
    monkeypatch.setattr(service,'read_sales',moved)
    with Session(cinema_store) as db:
        page=service.list_sales(db,film_id=101,theater_id=1,show_date=day,
            evening=change=='evening',start_after=time(17) if change=='after' else None,
            start_before=time(19) if change=='before' else None)
    assert page['items']==[]


def test_candidate_ids_do_not_load_seat_maps(sales_client, cinema_store, monkeypatch):
    from cinema_service import service
    client, keys = sales_client
    with Session(cinema_store) as db:
        show = db.get(Showtime, 1)
        show.sales_state = 'OPEN'
        day = show.show_date
        db.commit()
    monkeypatch.setattr(service, 'read_sales', lambda *a, **k: pytest.fail('Candidate query loaded seats'))
    from sqlalchemy import text
    with cinema_store.begin() as conn:
        conn.execute(text("""INSERT INTO showtimes(film_id,room_id,format_id,show_date,start_time,end_time,status,catalog_film_snapshot,sales_state)
            SELECT s.film_id,s.room_id,s.format_id,s.show_date+g.i,s.start_time,s.end_time,s.status,s.catalog_film_snapshot,s.sales_state
            FROM showtimes s CROSS JOIN generate_series(1,10200) AS g(i) WHERE s.id=1"""))
    response = client.get('/internal/v1/sales/candidates', headers={'X-Service-Key': keys['booking']})
    assert response.status_code == 200
    assert response.json() == [101]
    assert client.get('/internal/v1/sales/candidates', params={'show_date': (day-timedelta(days=1)).isoformat()}, headers={'X-Service-Key': keys['booking']}).json() == []
