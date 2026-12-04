from importlib.util import find_spec
import pytest
from sqlalchemy import select
from sqlmodel import Session
from booking_service.models import SeatStatus
from booking_service import sales
from test_booking import ready


def test_inventory_initialization_is_explicit_and_additive(ready):
    assert find_spec('booking_service.seat_inventory') is not None
    from booking_service.seat_inventory import sync_inventory
    with Session(ready) as db:
        db.execute(__import__("sqlalchemy").delete(SeatStatus))
        db.commit()
        config = sales.configuration(db, 1)
        first = sync_inventory(db, config)
        db.commit()
        assert first['seat_count'] == 2
        row = db.scalar(select(SeatStatus).where(SeatStatus.seat_id == 1))
        row.status = 'BOOKED'
        db.commit()
        assert sync_inventory(db, config) == first
        db.commit()
        assert len(list(db.scalars(select(SeatStatus)))) == 2
        assert db.get(SeatStatus, row.id).status == 'BOOKED'


def test_missing_inventory_is_not_available(ready):
    assert find_spec('booking_service.seat_inventory') is not None
    from booking_service.seat_inventory import require_inventory, InventoryNotReadyError
    with Session(ready) as db:
        db.execute(__import__("sqlalchemy").delete(SeatStatus))
        db.commit()
        with pytest.raises(InventoryNotReadyError):
            require_inventory(db, sales.configuration(db, 1))
        assert list(db.scalars(select(SeatStatus))) == []
