from datetime import datetime, time, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from sqlalchemy import select, func, and_, or_, text
from .models.sales import SalesConfiguration
from .models import Booking, SeatStatus, Ticket
from .schemas.sales import SalesSnapshot


def lock_showtime(db, showtime_id: int) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(7810,:id)"), {"id": showtime_id})


def current_config(db, showtime_id: int, *, lock: bool = False, required: bool = True):
    if lock:
        lock_showtime(db, showtime_id)
    row = db.execute(
        select(SalesConfiguration).where(
            SalesConfiguration.showtime_id == showtime_id,
            SalesConfiguration.is_current.is_(True),
        )
    ).scalar_one_or_none()
    if row is None and required:
        raise HTTPException(409, "Suất chưa có cấu hình bán vé đã xác nhận")
    return row


def configuration(db, showtime_id, version=None, *, lock=False, require_open=False):
    row = current_config(db, showtime_id, lock=lock, required=True)
    if require_open and not row.is_open:
        raise HTTPException(409, "Suất đang đóng nhận giữ ghế mới")
    if version is None or version == row.sales_version:
        return row
    config = db.get(SalesConfiguration, (showtime_id, version))
    if config is None:
        raise HTTPException(409, "Thiếu phiên bản bán vé đã xác nhận")
    return config


def current_query():
    from sqlmodel import select as model_select
    return model_select(SalesConfiguration).where(SalesConfiguration.is_current.is_(True))


def future_query(film_id=None, theater_id=None, show_date=None, evening=False, *, start_after: time | None = None):
    now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    query = current_query().where(
        SalesConfiguration.is_open.is_(True),
        SalesConfiguration.status == "ACTIVE",
        or_(
            SalesConfiguration.show_date > now.date(),
            and_(
                SalesConfiguration.show_date == now.date(),
                SalesConfiguration.start_time > now.time().replace(tzinfo=None),
            ),
        ),
    )
    if film_id is not None:
        query = query.where(SalesConfiguration.film_id == film_id)
    if theater_id is not None:
        query = query.where(SalesConfiguration.theater_id == theater_id)
    if show_date is not None:
        query = query.where(SalesConfiguration.show_date == show_date)
    if evening:
        query = query.where(SalesConfiguration.start_time >= time(18))
    if start_after is not None:
        query = query.where(SalesConfiguration.start_time >= start_after)
    return query.order_by(SalesConfiguration.show_date, SalesConfiguration.start_time, SalesConfiguration.showtime_id)


def seat_rows(config):
    from decimal import Decimal
    rows = []
    for seat in config.snapshot["seats"]:
        rows.append((
            SimpleNamespace(id=seat["id"], seat_name=seat["seat_name"], room_id=config.room_id,
                            seat_type_id=seat["seat_type_id"], status=seat["status"]),
            SimpleNamespace(id=seat["seat_type_id"], room_id=config.room_id, name=seat["seat_type"],
                            base_price=Decimal(seat["price"])),
        ))
    return rows


def stats(db, showtime_id, *, seat_id=None, config=None):
    from .reservations import count_live_holds, RedisUnavailableError
    now_utc = datetime.now(timezone.utc)
    cfg = config if config is not None else current_config(db, showtime_id, required=False)
    if cfg is not None:
        seat_ids = [s["id"] for s in cfg.snapshot["seats"]]
        try:
            live_holds = count_live_holds(showtime_id, seat_ids)
        except RedisUnavailableError as exc:
            raise HTTPException(503, "Dịch vụ giữ ghế tạm thời không khả dụng") from exc
    else:
        live_holds = 0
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


def command(row, epoch, action):
    if epoch < row.epoch or (epoch == row.epoch and row.action != action):
        raise HTTPException(409, "Lệnh bán vé cũ đã bị thay thế")
    repeated = epoch == row.epoch
    if not repeated:
        row.epoch, row.action = epoch, action
    return repeated


def close(db, showtime_id, epoch):
    row = current_config(db, showtime_id, lock=True, required=False)
    if row is None:
        db.commit()
        return {"epoch": epoch, "is_open": False, "sales_version": None}
    command(row, epoch, "CLOSE")
    row.is_open = False
    db.commit()
    return {"epoch": row.epoch, "is_open": False, "sales_version": row.sales_version}


def install(db, snapshot: SalesSnapshot, digest, epoch):
    if snapshot.digest() != digest:
        raise HTTPException(409, "Checksum cấu hình bán vé không khớp")
    row = current_config(db, snapshot.showtime_id, lock=True, required=False)
    if row is None:
        existing = db.get(SalesConfiguration, (snapshot.showtime_id, snapshot.sales_version))
        if existing and existing.digest != digest:
            raise HTTPException(409, "Không thể thay nội dung phiên bản đã công bố")
        if existing is None:
            db.add(
                SalesConfiguration(
                    showtime_id=snapshot.showtime_id,
                    sales_version=snapshot.sales_version,
                    digest=digest,
                    film_id=snapshot.film_id,
                    room_id=snapshot.room.id,
                    theater_id=snapshot.theater.id,
                    show_date=snapshot.show_date,
                    start_time=snapshot.start_time,
                    end_time=snapshot.end_time,
                    status=snapshot.status,
                    snapshot=snapshot.model_dump(mode="json"),
                    is_current=True,
                    is_open=False,
                    epoch=epoch,
                    action="IMPORT",
                )
            )
        else:
            existing.is_current = True
            existing.is_open = False
            existing.epoch = epoch
            existing.action = "IMPORT"
        db.commit()
        return {
            "showtime_id": snapshot.showtime_id,
            "sales_version": snapshot.sales_version,
            "digest": digest,
            "acknowledged": True,
            "epoch": epoch,
        }

    repeated = command(row, epoch, "IMPORT")
    if row.is_open:
        raise HTTPException(409, "Phải đóng bán trước khi thay cấu hình")
    existing = db.get(SalesConfiguration, (snapshot.showtime_id, snapshot.sales_version))
    if repeated and (row.sales_version != snapshot.sales_version or existing is None or existing.digest != digest):
        raise HTTPException(409, "Không thể tái sử dụng lệnh cho cấu hình khác")
    if existing and existing.digest != digest:
        raise HTTPException(409, "Không thể thay nội dung phiên bản đã công bố")
    if snapshot.sales_version < row.sales_version:
        raise HTTPException(409, "Phiên bản bán vé đã cũ")
    pending = stats(db, snapshot.showtime_id, config=row)
    if not repeated and (pending["live_holds"] or pending["pending_bookings"]):
        raise HTTPException(409, "Còn hold hoặc đơn đang xử lý")
    if snapshot.sales_version != row.sales_version:
        if pending["bookings"]:
            old_facts = row.snapshot
            if any(old_facts[key] != snapshot.model_dump(mode="json")[key] for key in ("film_id", "format_id", "show_date", "start_time", "end_time")) or row.room_id != snapshot.room.id:
                raise HTTPException(409, "Lịch đã có đơn; phải giữ nguyên lịch sử")
        occupied = db.scalars(select(SeatStatus.seat_id).where(SeatStatus.showtime_id == snapshot.showtime_id, SeatStatus.status == "BOOKED")).all()
        old_seats = {seat["id"]: seat for seat in row.snapshot["seats"]}
        new_seats = {seat.id: seat for seat in snapshot.seats}
        for seat_id in occupied:
            seat = new_seats.get(seat_id)
            if seat is None or seat.status != "ACTIVE" or seat.seat_name != old_seats[seat_id]["seat_name"] or seat.seat_type_id != old_seats[seat_id]["seat_type_id"]:
                raise HTTPException(409, "Không thể thay ghế đã bán")
        row.is_current = False
        db.flush()
        if existing is None:
            db.add(
                SalesConfiguration(
                    showtime_id=snapshot.showtime_id,
                    sales_version=snapshot.sales_version,
                    digest=digest,
                    film_id=snapshot.film_id,
                    room_id=snapshot.room.id,
                    theater_id=snapshot.theater.id,
                    show_date=snapshot.show_date,
                    start_time=snapshot.start_time,
                    end_time=snapshot.end_time,
                    status=snapshot.status,
                    snapshot=snapshot.model_dump(mode="json"),
                    is_current=True,
                    is_open=False,
                    epoch=row.epoch,
                    action=row.action,
                )
            )
        else:
            existing.is_current = True
            existing.is_open = False
            existing.epoch = row.epoch
            existing.action = row.action
    db.commit()
    return {
        "showtime_id": snapshot.showtime_id,
        "sales_version": snapshot.sales_version,
        "digest": digest,
        "acknowledged": True,
        "epoch": row.epoch,
    }


def open_sales(db, showtime_id, version, digest, epoch):
    row = current_config(db, showtime_id, lock=True, required=True)
    command(row, epoch, "OPEN")
    if row.sales_version != version or row.digest != digest:
        raise HTTPException(409, "Chưa nhận đủ và xác nhận phiên bản bán vé")
    if row.status != "ACTIVE" or row.snapshot["room"]["status"] != "ACTIVE":
        raise HTTPException(409, "Cấu hình không thể mở bán")
    now_local = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).replace(tzinfo=None)
    if datetime.combine(row.show_date, row.start_time) <= now_local or not any(s["status"] == "ACTIVE" for s in row.snapshot["seats"]):
        raise HTTPException(409, "Suất đã bắt đầu hoặc chưa có ghế bán")
    row.is_open = True
    db.commit()
    return {"epoch": row.epoch, "is_open": True, "sales_version": version, "digest": digest}
