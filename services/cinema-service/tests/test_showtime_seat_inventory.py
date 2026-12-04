from datetime import date, timedelta
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlmodel import Session as BookingSession
from booking_service.models import SeatStatus
from booking_service.seat_inventory import sync_inventory
from booking_support import booking_store
from cinema_service import service
from cinema_service.clients import RemoteFailure
from cinema_service.models import CinemaRoom, Showtime
from test_cinema_protocol import seed, Peer


class InventoryPeer(Peer):
    def __init__(self, engine, fail=False):
        super().__init__()
        self.engine, self.fail = engine, fail

    def catalog(self, *args, **kwargs):
        return [dict(id=101, title='Independent film', catalog_version=1, format_ids=[201],
                     formats=['2D'], duration_minutes=90)]

    def sync_seat_inventory(self, config):
        with BookingSession(self.engine) as db:
            result = sync_inventory(db, config)
            db.commit()
        if self.fail:
            raise RemoteFailure(503, 'ACK lost')
        return result


def new_show():
    return dict(film_id=101, format_id=201, room_id=1,
                show_date=(date.today()+timedelta(days=6)).isoformat(),
                start_time='18:00:00', end_time='20:00:00')


def test_admin_creation_seeds_inventory_before_open(cinema_store, booking_store):
    seed(cinema_store)
    result = service.mutate(cinema_store, InventoryPeer(booking_store), 'SHOW_CREATE', new_show(), 1, None)
    assert result['sales_state'] == 'OPEN'
    with BookingSession(booking_store) as db:
        assert [r.seat_id for r in db.scalars(select(SeatStatus).where(SeatStatus.showtime_id == result['id']))] == [1]


def test_lost_ack_leaves_closed_show_and_open_retry_is_idempotent(cinema_store, booking_store):
    seed(cinema_store)
    peer = InventoryPeer(booking_store, fail=True)
    with pytest.raises(HTTPException) as exc:
        service.mutate(cinema_store, peer, 'SHOW_CREATE', new_show(), 1, None)
    assert exc.value.status_code == 503
    show_id = exc.value.detail['showtime_id']
    with Session(cinema_store) as db:
        assert db.get(Showtime, show_id).sales_state == 'CLOSED'
    peer.fail = False
    assert service.mutate(cinema_store, peer, 'OPEN', {}, 1, show_id)['sales_state'] == 'OPEN'
    with BookingSession(booking_store) as db:
        assert len(list(db.scalars(select(SeatStatus).where(SeatStatus.showtime_id == show_id)))) == 1


def test_sync_only_does_not_open_closed_show(cinema_store, booking_store):
    seed(cinema_store)
    assert hasattr(service, 'repair_seat_inventory')
    result = service.repair_seat_inventory(cinema_store, InventoryPeer(booking_store), 1)
    assert result['seat_count'] == 1
    with Session(cinema_store) as db:
        assert db.get(Showtime, 1).sales_state == 'CLOSED'


def test_inventory_export_includes_closed_and_past_with_independent_coverage(cinema_store):
    from datetime import datetime, timezone, time
    from hashlib import sha256
    seed(cinema_store)
    with Session(cinema_store) as db:
        original = db.get(Showtime, 1)
        for identifier in [2, 3]:
            db.add(Showtime(id=identifier, film_id=101, format_id=201, room_id=1,
                show_date=date.today()-timedelta(days=identifier), start_time=time(18), end_time=time(20),
                status='CANCELLED', sales_state='CLOSED', catalog_film_snapshot=original.catalog_film_snapshot,
                deleted_at=datetime.now(timezone.utc) if identifier == 3 else None))
        db.commit()
        first = service.list_seat_inventories(db, limit=1)
        assert first['total_showtimes'] == 2 and first['showtime_ids_sha256'] == sha256(b'1,2').hexdigest()
        assert first['has_more'] and first['next_after_id'] == 1
        assert first['items'][0]['showtime_id'] == 1 and first['items'][0]['is_open'] is False
        second = service.list_seat_inventories(db, after_id=1, limit=1)
        assert [s['showtime_id'] for s in second['items']] == [2]
        assert not second['has_more'] and second['next_after_id'] is None


def test_seat_create_reopens_active_shows_before_syncing_closed_history(cinema_store, booking_store):
    seed(cinema_store)
    with Session(cinema_store) as db:
        db.get(CinemaRoom, 1).capacity = 2
        past = db.get(Showtime, 1)
        past.show_date = date.today() - timedelta(days=1)
        past.sales_state = 'CLOSED'
        db.commit()
    peer = InventoryPeer(booking_store)
    created = service.mutate(cinema_store, peer, 'SHOW_CREATE', new_show(), 1, None)
    assert created['sales_state'] == 'OPEN'
    synced_order = []
    original_sync = peer.sync_seat_inventory

    def ordered_sync(config):
        synced_order.append(config.showtime_id)
        if config.showtime_id == 1:
            raise RemoteFailure(503, 'past show failed')
        return original_sync(config)

    peer.sync_seat_inventory = ordered_sync
    with pytest.raises(HTTPException) as exc:
        service.mutate(cinema_store, peer, 'SEAT_CREATE', dict(seat_name='A2', seat_type_id=1), 1, None)
    assert exc.value.status_code == 503
    assert exc.value.detail['affected_showtime_ids'] == [1]
    assert synced_order == [created['id'], 1]
    with Session(cinema_store) as db:
        assert db.get(Showtime, created['id']).sales_state == 'OPEN'
    with BookingSession(booking_store) as db:
        assert [r.seat_id for r in db.scalars(select(SeatStatus).where(SeatStatus.showtime_id == created['id']).order_by(SeatStatus.seat_id))] == [1, 2]
