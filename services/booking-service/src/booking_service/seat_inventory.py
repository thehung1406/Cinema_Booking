"""Explicit, additive Cinema seat inventory. Runtime reads never create rows."""
from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from .models import SeatStatus
from .sales import lock_showtime


class InventoryNotReadyError(RuntimeError):
    pass


def require_inventory(db, config, *, for_update=False):
    ids = sorted(seat.id for seat in config.seats)
    query = select(SeatStatus).where(SeatStatus.showtime_id == config.showtime_id,
                                    SeatStatus.seat_id.in_(ids)).order_by(SeatStatus.seat_id)
    if for_update:
        query = query.with_for_update().execution_options(populate_existing=True)
    rows = list(db.scalars(query))
    if [row.seat_id for row in rows] != ids:
        raise InventoryNotReadyError('Dữ liệu ghế của suất chưa sẵn sàng')
    return rows


def sync_inventory(db, config):
    lock_showtime(db, config.showtime_id)
    stamp = datetime.now(timezone.utc)
    values = [dict(showtime_id=config.showtime_id, seat_id=seat.id, status='AVAILABLE',
                   version=0, created_at=stamp, updated_at=stamp) for seat in config.seats]
    if values:
        db.execute(insert(SeatStatus).values(values).on_conflict_do_nothing(
            index_elements=['showtime_id', 'seat_id']))
    require_inventory(db, config)
    return dict(showtime_id=config.showtime_id, seat_count=len(config.seats),
                configuration_digest=config.digest())
