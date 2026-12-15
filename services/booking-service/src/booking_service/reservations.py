"""PostgreSQL holds: short pessimistic transactions, fixed business deadlines."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from sqlalchemy import select, text, func
from .config import settings
from .models import Booking, SeatStatus, Ticket
from .sales import configuration, set_lock_timeout
from .seat_inventory import require_inventory, InventoryNotReadyError
from .tickets import TicketService


def now():
    return datetime.now(timezone.utc)


def db_now(db):
    return db.scalar(text('SELECT clock_timestamp()'))


def busy():
    return HTTPException(409, dict(code='SEAT_LOCK_BUSY', message='Ghế đang được xử lý. Vui lòng thử lại.'))


def lock_seats(db, show_id, seat_ids):
    ids = sorted(set(seat_ids))
    if not ids:
        return []
    rows = list(db.scalars(select(SeatStatus).where(SeatStatus.showtime_id == show_id,
        SeatStatus.seat_id.in_(ids)).order_by(SeatStatus.seat_id).with_for_update()
        .execution_options(populate_existing=True)))
    if [r.seat_id for r in rows] != ids:
        raise InventoryNotReadyError('Dữ liệu ghế của suất chưa sẵn sàng')
    return rows


def _clear_hold(row, stamp, *, status='AVAILABLE'):
    row.status = status
    row.hold_by_user_id = row.hold_token = row.hold_expired_at = None
    row.hold_configuration_digest = row.hold_attempt_id = None
    row.updated_at = stamp
    row.version += 1


def _pending_booking(db, show_id, user_id):
    return db.scalar(select(Booking).where(Booking.showtime_id == show_id,
        Booking.user_id == user_id, Booking.booking_status == 'PENDING').order_by(Booking.id)
        .with_for_update().execution_options(populate_existing=True))


def _user_holds(db, show_id, user_id, stamp):
    return list(db.scalars(select(SeatStatus).where(SeatStatus.showtime_id == show_id,
        SeatStatus.hold_by_user_id == user_id, SeatStatus.status == 'HOLD',
        SeatStatus.hold_expired_at > stamp).order_by(SeatStatus.seat_id)))


def verify_user_holds(db, show_id, user_id, seat_ids, configuration_digest, *, hold_token,
                      expected_expires_at=None, require_exact_set=True):
    rows = lock_seats(db, show_id, seat_ids)
    stamp = db_now(db)
    if not rows or not hold_token:
        return None
    group = _user_holds(db, show_id, user_id, stamp)
    if any(r.hold_attempt_id for r in group):
        raise busy()
    if require_exact_set and sorted(seat_ids) != [r.seat_id for r in group]:
        return None
    for row in rows:
        if (row.status != 'HOLD' or row.hold_by_user_id != user_id or row.hold_token != hold_token
            or row.hold_expired_at <= stamp or row.hold_attempt_id
            or (configuration_digest is not None and row.hold_configuration_digest != configuration_digest)
            or (expected_expires_at is not None and row.hold_expired_at != expected_expires_at)):
            return None
    deadlines = {r.hold_expired_at for r in rows}
    return rows[0].hold_expired_at if len(deadlines) == 1 else None


def release_booking(db, booking, *, locked_seats=None):
    ids = list(db.scalars(select(Ticket.seat_id).where(Ticket.booking_id == booking.id).order_by(Ticket.seat_id)))
    rows = (
        [locked_seats[i] for i in ids]
        if locked_seats is not None
        else lock_seats(db, booking.showtime_id, ids)
    )
    stamp = db_now(db)
    for row in rows:
        if row.status == 'HOLD' and row.hold_token == booking.hold_token and row.hold_by_user_id == booking.user_id:
            _clear_hold(row, stamp)
    TicketService.cancel_pending(db, booking.id)
    db.flush()


def expire_show(db, show_id):
    set_lock_timeout(db)
    stamp = db_now(db)
    expired = list(db.scalars(select(Booking).where(Booking.showtime_id == show_id,
        Booking.booking_status == 'PENDING', Booking.expires_at <= stamp).order_by(Booking.id)
        .with_for_update().execution_options(populate_existing=True)))
    expired = [b for b in expired if b.booking_status == 'PENDING' and b.expires_at <= stamp]
    booking_ids = [b.id for b in expired]
    ticket_seat_ids = (
        list(db.scalars(select(Ticket.seat_id).where(Ticket.booking_id.in_(booking_ids))))
        if booking_ids else []
    )
    hold_seat_ids = list(db.scalars(select(SeatStatus.seat_id).where(
        SeatStatus.showtime_id == show_id,
        SeatStatus.status == 'HOLD',
        SeatStatus.hold_expired_at <= stamp,
    )))
    all_seat_ids = sorted(set(ticket_seat_ids) | set(hold_seat_ids))
    locked_rows = lock_seats(db, show_id, all_seat_ids)
    locked_by_id = {r.seat_id: r for r in locked_rows}
    for booking in expired:
        booking.booking_status = 'EXPIRED'
        if booking.payment_status == 'PENDING':
            booking.payment_status = 'FAILED'
        release_booking(db, booking, locked_seats=locked_by_id)
        from .events import checkout_event
        checkout_event(db, booking, 'BookingExpired.v1')
    stamp = db_now(db)
    for row in locked_rows:
        if row.status == 'HOLD' and row.hold_expired_at <= stamp:
            _clear_hold(row, stamp)
    db.flush()
    return len(expired)


def count_live_holds(db, show_id):
    return db.scalar(select(func.count()).select_from(SeatStatus).where(SeatStatus.showtime_id == show_id,
        SeatStatus.status == 'HOLD', SeatStatus.hold_expired_at > db_now(db)))


def finalize_hold(db, show_id, user_id, hold_token, attempt_id, requested_ids, added_ids, *,
                  accepted, require_exact_selection, show_starts_at):
    set_lock_timeout(db)
    pending = _pending_booking(db, show_id, user_id)
    rows = lock_seats(db, show_id, requested_ids)
    stamp = db_now(db)
    group = _user_holds(db, show_id, user_id, stamp)
    valid = accepted and stamp < show_starts_at and all(
        r.status == 'HOLD' and r.hold_by_user_id == user_id and r.hold_token == hold_token
        and r.hold_expired_at > stamp and r.hold_attempt_id in {None, attempt_id} for r in rows)
    valid = valid and not any(r.hold_attempt_id not in {None, attempt_id} for r in group)
    valid = valid and all(r.hold_token == hold_token for r in group)
    valid = valid and len(group) <= 20
    valid = valid and (not require_exact_selection or sorted(requested_ids) == [r.seat_id for r in group])
    valid = valid and all(r.hold_attempt_id == attempt_id for r in rows if r.seat_id in added_ids)
    for row in rows:
        if row.status == 'HOLD' and row.hold_token == hold_token and row.hold_attempt_id == attempt_id:
            if valid:
                row.hold_attempt_id = None
            elif row.seat_id in added_ids and not (pending and pending.hold_token == hold_token):
                _clear_hold(row, stamp)
    db.flush()
    return bool(valid)


def hold(db, show_id, seat_ids, user_id, *, require_exact_selection=False):
    ids = sorted(set(seat_ids))
    if not ids or len(ids) != len(seat_ids) or len(ids) > 20 or min(ids) <= 0:
        raise HTTPException(400, 'Danh sách ghế không hợp lệ')
    db.rollback()
    config = configuration(db, show_id, require_open=True)
    seats = {s.id: s for s in config.seats}
    if not config.accepts_new_booking or config.room.status != 'ACTIVE':
        raise HTTPException(409, 'Suất không thể giữ ghế')
    if any(i not in seats or seats[i].status != 'ACTIVE' for i in ids):
        raise HTTPException(409, 'Ghế không thể giữ')
    attempt = str(uuid4())
    try:
        expire_show(db, show_id)
        db.commit()
        set_lock_timeout(db)
        if _pending_booking(db, show_id, user_id):
            raise HTTPException(409, 'Bạn đang có đơn chờ thanh toán cho suất này')
        require_inventory(db, config)
        stamp = db_now(db)
        group = _user_holds(db, show_id, user_id, stamp)
        if any(r.hold_attempt_id for r in group):
            raise busy()
        if group and any(r.hold_configuration_digest != config.digest() for r in group):
            raise HTTPException(409, 'Lượt giữ thuộc cấu hình bán vé khác')
        group_ids = {r.seat_id for r in group}
        if require_exact_selection and group_ids and group_ids != set(ids):
            raise HTTPException(409, 'Bạn đang giữ nhóm ghế khác. Hãy đổi ghế trước khi chọn lại.')
        if len(group_ids | set(ids)) > 20:
            raise HTTPException(400, 'Tối đa 20 ghế mỗi lượt giữ')
        rows = lock_seats(db, show_id, sorted(group_ids | set(ids)))
        stamp = db_now(db)
        for row in rows:
            if row.status == 'HOLD' and row.hold_expired_at <= stamp:
                _clear_hold(row, stamp)
        group = [r for r in rows if r.status == 'HOLD' and r.hold_by_user_id == user_id]
        if any(r.hold_attempt_id for r in group):
            raise busy()
        if group and any(r.hold_configuration_digest != config.digest() for r in group):
            raise HTTPException(409, 'Lượt giữ thuộc cấu hình bán vé khác')
        if any(r.seat_id in ids and r.status != 'AVAILABLE' and
               not (r.status == 'HOLD' and r.hold_by_user_id == user_id) for r in rows):
            raise HTTPException(409, 'Ghế đang được giữ hoặc đã bán')
        token = group[0].hold_token if group else str(uuid4())
        deadline = group[0].hold_expired_at if group else stamp + timedelta(seconds=settings.hold_seconds)
        added = [r.seat_id for r in rows if r.seat_id in ids and r.status == 'AVAILABLE']
        for row in rows:
            if row.seat_id in added:
                row.status, row.hold_by_user_id, row.hold_token = 'HOLD', user_id, token
                row.hold_expired_at, row.hold_configuration_digest = deadline, config.digest()
                row.hold_attempt_id, row.updated_at = attempt, stamp
                row.version += 1
        db.commit()
    except Exception:
        db.rollback()
        raise
    failure = None
    try:
        fresh = configuration(db, show_id, require_open=True)
        accepted = fresh.digest() == config.digest() and fresh.accepts_new_booking
    except HTTPException as exc:
        failure, accepted = exc, False
    try:
        starts = datetime.combine(config.show_date, config.start_time, ZoneInfo('Asia/Ho_Chi_Minh'))
        valid = finalize_hold(db, show_id, user_id, token, attempt, ids, added, accepted=accepted,
                              require_exact_selection=require_exact_selection, show_starts_at=starts)
        db.commit()
    except Exception:
        db.rollback()
        raise
    if not valid:
        raise failure or HTTPException(409, 'Ghế hoặc cấu hình đã thay đổi; vui lòng chọn lại')
    return [dict(seat_id=i, seat_name=seats[i].seat_name, status='HOLD',
                 hold_expired_at=deadline, hold_token=token) for i in ids]


def release(db, show_id, seat_ids, user_id, *, hold_token, cancel_all=False, expected_expires_at=None):
    try:
        expire_show(db, show_id)
        db.commit()
        set_lock_timeout(db)
        if _pending_booking(db, show_id, user_id):
            raise HTTPException(409, 'Đơn đang checkout; cần hủy đơn trước')
        ids = sorted(set(seat_ids))
        if cancel_all:
            ids = [r.seat_id for r in _user_holds(db, show_id, user_id, db_now(db))]
        count, stamp = 0, db_now(db)
        rows = lock_seats(db, show_id, ids)
        if db.scalar(select(Booking.id).where(Booking.showtime_id == show_id,
            Booking.user_id == user_id, Booking.booking_status == 'PENDING')):
            raise HTTPException(409, 'Đơn đang checkout; cần hủy đơn trước')
        for row in rows:
            if (row.status == 'HOLD' and row.hold_by_user_id == user_id and row.hold_token == hold_token
                and (expected_expires_at is None or row.hold_expired_at == expected_expires_at)):
                _clear_hold(row, stamp)
                count += 1
        db.commit()
        return count
    except Exception:
        db.rollback()
        raise


def availability(db, show_id, user_id=None, *, config=None):
    db.rollback()
    config = config if config is not None else configuration(db, show_id)
    stamp = db_now(db)
    rows = {r.seat_id: r for r in require_inventory(db, config)}
    pending_tokens = {r.hold_token for r in rows.values()
                      if r.hold_attempt_id and r.status == 'HOLD' and r.hold_expired_at > stamp}
    result = []
    for seat in config.seats:
        row = rows[seat.id]
        expired = row.status == 'HOLD' and row.hold_expired_at <= stamp
        status = 'AVAILABLE' if expired else row.status
        hold_expired_at = None if expired else row.hold_expired_at
        mine = status == 'HOLD' and row.hold_by_user_id == user_id and row.hold_token not in pending_tokens
        if status == 'AVAILABLE' and (not config.accepts_new_booking or config.room.status != 'ACTIVE' or seat.status != 'ACTIVE'):
            status = 'UNAVAILABLE'
        result.append(dict(seat_id=seat.id, seat_name=seat.seat_name, seat_type=seat.seat_type,
            price=float(seat.price), status=status, hold_expired_at=hold_expired_at,
            is_held_by_me=mine, hold_token=row.hold_token if mine else None))
    return result


def book_seats_pessimistic(db, booking, seat_ids):
    if not verify_user_holds(db, booking.showtime_id, booking.user_id, seat_ids, None,
        hold_token=booking.hold_token, expected_expires_at=booking.expires_at, require_exact_set=False):
        return False
    stamp = db_now(db)
    for row in lock_seats(db, booking.showtime_id, seat_ids):
        _clear_hold(row, stamp, status='BOOKED')
    db.flush()
    return True
