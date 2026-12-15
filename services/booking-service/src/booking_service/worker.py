"""Dedicated expiry owner; row locks (booking -> seat_id) serialize with checkout/payment/check-in."""
import logging
import time
from sqlalchemy import create_engine, select, func
from sqlmodel import Session
from cinema_platform.logging import service_logger
from .config import Settings
from .models import Booking, SeatStatus
from .reservations import expire_show

log = logging.getLogger('booking-expiry')


def tick(engine, *, cursor=None):
    cursor = cursor if cursor is not None else [0]
    due = select(Booking.showtime_id).where(Booking.booking_status == 'PENDING', Booking.expires_at <= func.clock_timestamp()).union(
        select(SeatStatus.showtime_id).where(SeatStatus.status == 'HOLD', SeatStatus.hold_expired_at <= func.clock_timestamp())).subquery()
    with Session(engine) as db:
        query = select(due.c.showtime_id).order_by(due.c.showtime_id).limit(100)
        ids = list(db.scalars(query.where(due.c.showtime_id > cursor[0])))
        if not ids and cursor[0]:
            ids = list(db.scalars(query))
    cursor[0] = ids[-1] if ids else 0
    count = 0
    for show_id in ids:
        try:
            with Session(engine) as db:
                expired = expire_show(db, show_id)
                db.commit()
                count += expired
        except Exception as exc:
            log.warning('expiry deferred show=%s type=%s', show_id, type(exc).__name__)
    return count


def main():
    settings = Settings()
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    log = service_logger("booking-expiry")
    cursor = [0]
    while True:
        try:
            if settings.writes_enabled:
                tick(engine, cursor=cursor)
        except Exception as exc:
            log.warning("expiry deferred type=%s", type(exc).__name__)
        time.sleep(1)


if __name__ == "__main__":
    main()
