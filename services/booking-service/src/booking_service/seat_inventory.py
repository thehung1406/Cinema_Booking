"""Explicit, additive Cinema seat inventory. Runtime reads never create rows."""
from datetime import datetime, timezone
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from .models import SeatStatus, Booking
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


def backfill(engine, cinema_client, *, apply=False, frozen=False, booking_client=None):
    from hashlib import sha256
    from sqlmodel import Session
    from .config import settings
    from .schemas.sales import SalesRead
    if apply and (not frozen or settings.writes_enabled
                  or cinema_client('/internal/v1/migration/state').get('writes_enabled') is not False):
        raise ValueError('Freeze Cinema and Booking before applying seat inventory')
    if apply and (booking_client is None or booking_client('/internal/v1/migration/state').get('writes_enabled') is not False):
        raise ValueError('Verify the running Booking API is frozen before applying seat inventory')
    configs, cursor, manifest = [], 0, None
    while True:
        page = cinema_client('/internal/v1/seat-inventories', after_id=cursor, limit=200)
        coverage = (page.get('total_showtimes'), page.get('showtime_ids_sha256'))
        if type(coverage[0]) is not int or coverage[0] < 0 or not isinstance(coverage[1], str):
            raise ValueError('Cinema inventory coverage manifest is required')
        if manifest is not None and manifest != coverage:
            raise ValueError('Cinema inventory coverage changed during export')
        manifest = coverage
        items = [SalesRead.model_validate(item) for item in page['items']]
        ids = [item.showtime_id for item in items]
        if len(ids) > 200 or ids != sorted(set(ids)) or any(i <= cursor for i in ids):
            raise ValueError('Invalid Cinema inventory page')
        configs.extend(items)
        if page.get('has_more') is False:
            break
        if page.get('has_more') is not True or not ids or page.get('next_after_id') != ids[-1]:
            raise ValueError('Invalid Cinema inventory cursor')
        cursor = ids[-1]
    ids_digest = sha256(','.join(str(c.showtime_id) for c in configs).encode()).hexdigest()
    if manifest != (len(configs), ids_digest):
        raise ValueError('Cinema inventory coverage is incomplete')
    report = dict(showtimes=len(configs), expected_seats=sum(len(c.seats) for c in configs),
                  missing_seats=0, booked_preserved=0, applied=apply)
    with Session(engine) as db:
        if apply and (db.scalar(select(Booking.id).where(Booking.booking_status == 'PENDING').limit(1))
            or db.scalar(select(SeatStatus.id).where(SeatStatus.status == 'HOLD',
                SeatStatus.hold_expired_at > text('clock_timestamp()')).limit(1))):
            raise ValueError('Drain pending checkouts and live holds before backfill')
        for config in configs:
            rows = list(db.scalars(select(SeatStatus).where(SeatStatus.showtime_id == config.showtime_id)))
            expected = {s.id for s in config.seats}
            if any(r.status == 'BOOKED' and r.seat_id not in expected for r in rows):
                raise ValueError(f'Booked seats conflict with Cinema showtime {config.showtime_id}')
            report['missing_seats'] += len(expected - {r.seat_id for r in rows})
            report['booked_preserved'] += sum(r.status == 'BOOKED' for r in rows)
        if apply:
            for config in configs:
                sync_inventory(db, config)
            db.commit()
    return report


def main():
    import argparse
    import json
    import os
    import httpx
    from sqlalchemy import create_engine
    from .config import settings
    parser = argparse.ArgumentParser(description='Explicit Cinema seat inventory backfill')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true')
    mode.add_argument('--dry-run', action='store_true')
    parser.add_argument('--frozen', action='store_true')
    args = parser.parse_args()
    key = os.environ.get('OPERATOR_SERVICE_KEY', '')
    if len(key) < 32:
        parser.error('OPERATOR_SERVICE_KEY is required for the Cinema inventory read')
    engine = create_engine(settings.database_url, pool_pre_ping=True)
    try:
        with httpx.Client(base_url=settings.cinema_origin, headers={'X-Service-Key': key},
                          timeout=10, trust_env=False, follow_redirects=False) as http, httpx.Client(
                          base_url=settings.booking_origin, headers={'X-Service-Key': key},
                          timeout=10, trust_env=False, follow_redirects=False) as booking_http:
            def cinema(path, **params):
                response = http.get(path, params=params)
                response.raise_for_status()
                return response.json()
            def booking(path):
                response = booking_http.get(path)
                response.raise_for_status()
                return response.json()
            print(json.dumps(backfill(engine, cinema, apply=args.apply, frozen=args.frozen, booking_client=booking)))
    finally:
        engine.dispose()


if __name__ == '__main__':
    main()
