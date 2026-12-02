from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from fastapi import HTTPException
from sqlalchemy import select, func, and_, or_, text
from .models import Booking, SeatStatus, Ticket
from .schemas.sales import SalesRead
from .config import settings
import httpx


def lock_showtime(db, showtime_id):
    db.execute(text("SELECT pg_advisory_xact_lock(7810,:id)"), {"id": showtime_id})


def _read(path, **params):
    if len(settings.service_key) < 32:
        raise HTTPException(503, "Internal service credential not configured")
    try:
        with httpx.Client(timeout=5, trust_env=False, follow_redirects=False) as http:
            response = http.get(settings.cinema_origin + '/internal/v1/sales' + path,
                headers={"X-Service-Key": settings.service_key},
                params={k: str(v).lower() if isinstance(v, bool) else str(v) for k,v in params.items() if v is not None})
        if response.status_code == 404:
            raise HTTPException(409, "Suất không còn tồn tại")
        if response.status_code != 200:
            raise HTTPException(503, "Cinema chưa sẵn sàng")
        return response.json()
    except (httpx.RequestError, ValueError) as exc:
        raise HTTPException(503, "Cinema chưa sẵn sàng") from exc


def configuration(db, showtime_id, *, require_open=False):
    # Callers must release Booking write locks before performing a Cinema read.
    try:
        item = SalesRead.model_validate(_read(f'/{showtime_id}'))
        if item.showtime_id != showtime_id:
            raise ValueError('Wrong showtime')
    except ValueError as exc:
        raise HTTPException(503, "Cấu hình Cinema không hợp lệ") from exc
    if require_open and not item.is_open:
        raise HTTPException(409, "Suất đang đóng nhận giữ ghế mới")
    return item


def future_configs(film_id=None, theater_id=None, show_date=None, evening=False, *, start_after=None, start_before=None):
    offset = 0
    while True:
        body = _read('', film_id=film_id, theater_id=theater_id, show_date=show_date, evening=evening,
                     start_after=start_after, start_before=start_before, offset=offset, limit=200)
        try:
            if not isinstance(body, dict) or type(body.get('has_more')) is not bool or not isinstance(body.get('items'), list) or len(body['items']) > 200:
                raise ValueError('Invalid page')
            items = [SalesRead.model_validate(row) for row in body['items']]
            if body['has_more'] and body.get('next_offset') != offset + 200:
                raise ValueError('Invalid page cursor')
        except ValueError as exc:
            raise HTTPException(503, "Danh sách Cinema không hợp lệ") from exc
        yield from items
        if not body['has_more']:
            break
        offset += 200
        if offset > 10000:
            raise HTTPException(503, "Danh sách suất vượt giới hạn tra cứu")


def seat_rows(config):
    from decimal import Decimal
    return [(SimpleNamespace(id=s.id, seat_name=s.seat_name, room_id=config.room_id,
                             seat_type_id=s.seat_type_id, status=s.status),
             SimpleNamespace(id=s.seat_type_id, room_id=config.room_id, name=s.seat_type,
                             base_price=Decimal(s.price))) for s in config.seats]


def stats(db, showtime_id, *, seat_id=None, config=None):
    from .reservations import count_live_holds, RedisUnavailableError
    now_utc = datetime.now(timezone.utc)
    try:
        live_holds = count_live_holds(showtime_id)
    except RedisUnavailableError as exc:
        raise HTTPException(503, "Dịch vụ giữ ghế tạm thời không khả dụng") from exc
    pending = select(func.count()).select_from(Booking).where(
        Booking.showtime_id == showtime_id,
        Booking.booking_status == "PENDING",
        or_(
            Booking.expires_at > now_utc,
            and_(Booking.expires_at.is_(None), Booking.booking_date > now_utc - timedelta(minutes=10)),
        ),
    )
    history = select(func.count()).select_from(Booking).where(Booking.showtime_id == showtime_id)
    refs = select(func.count()).select_from(Ticket).join(Booking, Booking.id == Ticket.booking_id).where(Booking.showtime_id == showtime_id)
    if seat_id is not None:
        refs = refs.where(Ticket.seat_id == seat_id)
    booked = list(db.scalars(select(SeatStatus.seat_id).where(SeatStatus.showtime_id == showtime_id, SeatStatus.status == "BOOKED")))
    return dict(
        live_holds=live_holds,
        pending_bookings=db.scalar(pending),
        bookings=db.scalar(history),
        seat_references=db.scalar(refs),
        booked_seat_ids=booked,
    )
