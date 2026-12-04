import pytest
from sqlalchemy import select
from sqlmodel import Session
from booking_service import sales
from booking_service.config import settings
from booking_service.models import SeatStatus
from test_booking import ready


def test_backfill_is_dry_by_default_and_apply_requires_both_stores_frozen(ready, monkeypatch):
    from booking_service import seat_inventory
    assert hasattr(seat_inventory, 'backfill')
    with Session(ready) as db:
        db.execute(__import__("sqlalchemy").delete(SeatStatus))
        db.commit()
        config = sales.configuration(db, 1).model_dump(mode='json')
    def cinema(path, **params):
        if path.endswith('/state'):
            return dict(writes_enabled=False)
        from hashlib import sha256
        return dict(items=[config], has_more=False, next_after_id=None,
                    total_showtimes=1, showtime_ids_sha256=sha256(b'1').hexdigest())
    report = seat_inventory.backfill(ready, cinema)
    assert report['missing_seats'] == 2
    with Session(ready) as db:
        assert not list(db.scalars(select(SeatStatus)))
    with pytest.raises(ValueError):
        seat_inventory.backfill(ready, cinema, apply=True)
    monkeypatch.setattr(settings, 'writes_enabled', False)
    with pytest.raises(ValueError, match='running Booking'):
        seat_inventory.backfill(ready, cinema, apply=True, frozen=True)
    with pytest.raises(ValueError, match='running Booking'):
        seat_inventory.backfill(ready, cinema, apply=True, frozen=True, booking_client=lambda _: dict(writes_enabled=True))
    assert seat_inventory.backfill(ready, cinema, apply=True, frozen=True, booking_client=cinema)['missing_seats'] == 2
    assert seat_inventory.backfill(ready, cinema, apply=True, frozen=True, booking_client=cinema)['missing_seats'] == 0


def test_backfill_rejects_export_missing_a_manifest_show(ready):
    from booking_service.seat_inventory import backfill
    from hashlib import sha256
    with Session(ready) as db:
        config = sales.configuration(db, 1).model_dump(mode='json')
    def cinema(path, **params):
        return dict(items=[config], has_more=False, next_after_id=None,
            total_showtimes=2, showtime_ids_sha256=sha256(b'1,2').hexdigest())
    with pytest.raises(ValueError, match='coverage'):
        backfill(ready, cinema)


def test_backfill_never_removes_booked_seat_missing_from_cinema(ready):
    from booking_service.seat_inventory import backfill
    from hashlib import sha256
    with Session(ready) as db:
        row = db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 2))
        row.status = 'BOOKED'
        db.commit()
        config = sales.configuration(db, 1).model_dump(mode='json')
        config['seats'] = config['seats'][:1]
        config['seat_count'] = 1
    def cinema(path, **params):
        return dict(items=[config], has_more=False, next_after_id=None,
            total_showtimes=1, showtime_ids_sha256=sha256(b'1').hexdigest())
    with pytest.raises(ValueError, match='Booked seats conflict'):
        backfill(ready, cinema)
    with Session(ready) as db:
        assert db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 2)).status == 'BOOKED'
