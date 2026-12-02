from contextlib import contextmanager
from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import price_deadline
from .clients import RemoteFailure
from .contracts import SalesSnapshot
from .models import CinemaRoom, RoomType, Seat, SeatType, Showtime, Theater, utcnow
from .schemas import PriceWrite, RoomWrite, SeatWrite, ShowtimeWrite

SALES_ACTIONS = {"OPEN", "CLOSE", "PUBLISH"}
ROOM_LOCK_NAMESPACE = 7811
ROOM_TYPE_LOCK = 7812
LOCAL_TIMEZONE = ZoneInfo("Asia/Ho_Chi_Minh")


def local_now():
    return datetime.now(LOCAL_TIMEZONE).replace(tzinfo=None)


def data(row):
    hidden = {"control_epoch"} if isinstance(row, Showtime) else set()
    if isinstance(row, (Seat, Showtime)):
        hidden.add("deleted_at")
    if isinstance(row, Showtime):
        hidden.add("catalog_film_snapshot")
    values = {
        c.name: getattr(row, c.name)
        for c in row.__table__.columns
        if c.name not in hidden
    }
    if isinstance(row, CinemaRoom):
        values["room_type"] = row.room_type
    if isinstance(row, Showtime) and row.deleted_at and not row.sales_acknowledged:
        values["deletion_pending"] = True
    return jsonable_encoder(values, custom_encoder={Decimal: str})


def get(db, model, item_id, *, lock=False, allow_deleted=False):
    query = select(model).where(model.id == item_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    item = db.scalar(query)
    if item is None or (getattr(item, "deleted_at", None) and not allow_deleted):
        raise HTTPException(404, "Không tìm thấy dữ liệu")
    return item


def save_room_type(db, item):
    db.add(item)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
        if constraint == "uq_room_types_code_lower":
            raise HTTPException(409, "Mã loại phòng đã tồn tại") from exc
        raise


def delete_room_type(db, room_type_id):
    db.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": ROOM_TYPE_LOCK})
    item = get(db, RoomType, room_type_id, lock=True)
    if (
        db.scalar(
            select(CinemaRoom.id)
            .where(CinemaRoom.room_type_id == room_type_id)
            .limit(1)
        )
        is not None
    ):
        raise HTTPException(409, "Loại phòng còn được sử dụng")
    db.delete(item)


def pending_showtime_deletion():
    return and_(
        Showtime.deleted_at.is_not(None),
        Showtime.sales_version > 0,
        Showtime.sales_acknowledged.is_(False),
    )


def room_shows(db, room_id, *, include_pending_deletions=False):
    visible = Showtime.deleted_at.is_(None)
    if include_pending_deletions:
        visible = or_(visible, pending_showtime_deletion())
    return list(
        db.scalars(
            select(Showtime)
            .where(Showtime.room_id == room_id, visible)
            .order_by(Showtime.id)
        )
    )


def snapshot(db, show, version):
    room = get(db, CinemaRoom, show.room_id, allow_deleted=show.deleted_at is not None)
    theater = get(db, Theater, room.theater_id)
    rows = db.execute(
        select(Seat, SeatType)
        .join(SeatType, SeatType.id == Seat.seat_type_id)
        .where(Seat.room_id == room.id, Seat.deleted_at.is_(None))
        .order_by(Seat.id)
    ).all()
    return SalesSnapshot(
        showtime_id=show.id,
        sales_version=version,
        film_id=show.film_id,
        format_id=show.format_id,
        film=show.catalog_film_snapshot,
        room={
            "id": room.id,
            "theater_id": room.theater_id,
            "name": room.name,
            "capacity": room.capacity,
            "room_type": room.room_type,
            "status": room.status,
        },
        theater={
            "id": theater.id,
            "name": theater.name,
            "address": theater.address,
            "city": theater.city,
        },
        show_date=show.show_date,
        start_time=show.start_time,
        end_time=show.end_time,
        status="CANCELLED" if show.deleted_at is not None else show.status,
        seat_count=len(rows),
        seats=[
            {
                "id": seat.id,
                "seat_name": seat.seat_name,
                "seat_type_id": seat_type.id,
                "seat_type": seat_type.name,
                "price": seat_type.base_price,
                "status": seat.status,
            }
            for seat, seat_type in rows
        ],
    )


def may_open(item):
    return (
        item.status == "ACTIVE"
        and item.room.status == "ACTIVE"
        and any(seat.status == "ACTIVE" for seat in item.seats)
        and datetime.combine(item.show_date, item.start_time) > local_now()
    )


def validate_local(db, kind, body, room_id, target_id):
    room = get(db, CinemaRoom, room_id)
    if kind.startswith("SEAT"):
        if room.status != "ACTIVE":
            raise HTTPException(409, "Phòng không hoạt động")
        if target_id and get(db, Seat, target_id).room_id != room_id:
            raise HTTPException(404, "Ghế không thuộc phòng")
        if kind == "SEAT_DELETE":
            return
        item = SeatWrite.model_validate(body)
        seat_type = get(db, SeatType, item.seat_type_id)
        if seat_type.room_id != room_id:
            raise HTTPException(400, "Loại ghế phải thuộc phòng đang chọn")
        if not target_id and live_seat_count(db, room_id) >= room.capacity:
            raise HTTPException(409, "Phòng đã đủ sức chứa")
        duplicate = select(Seat.id).where(
            Seat.room_id == room_id,
            Seat.seat_name == item.seat_name,
            Seat.deleted_at.is_(None),
            Seat.id != (target_id or 0),
        )
        if db.scalar(duplicate) is not None:
            raise HTTPException(409, "Vị trí ghế đã tồn tại")

    elif kind == "ROOM_UPDATE":
        try:
            item = RoomWrite.model_validate(body)
        except ValidationError as exc:
            raise HTTPException(422, "Dữ liệu phòng chiếu không hợp lệ") from exc
        get(db, Theater, item.theater_id)
        room_type = get(db, RoomType, item.room_type_id, lock=True)
        if item.capacity < live_seat_count(db, room_id):
            raise HTTPException(409, "Sức chứa không được nhỏ hơn số ghế hiện có")
        if item.theater_id != room.theater_id and room_shows(db, room_id):
            raise HTTPException(409, "Phòng đã có lịch; không thể chuyển rạp")
        duplicate = select(CinemaRoom.id).where(
            CinemaRoom.theater_id == item.theater_id,
            CinemaRoom.name == item.name,
            CinemaRoom.deleted_at.is_(None),
            CinemaRoom.id != room_id,
        )
        if db.scalar(duplicate) is not None:
            raise HTTPException(409, "Tên phòng đã tồn tại")
        now = local_now()
        if item.status != "ACTIVE" and any(
            show.status == "ACTIVE"
            and datetime.combine(show.show_date, show.end_time) > now
            for show in room_shows(db, room_id)
        ):
            raise HTTPException(
                409, "Phòng có lịch chưa kết thúc; cần xử lý lịch trước bảo trì"
            )
        return room_type

    elif kind == "ROOM_DELETE":
        if room_shows(db, room_id):
            raise HTTPException(409, "Phòng đã có lịch chiếu")

    elif kind.startswith("PRICE"):
        seat_type = get(db, SeatType, target_id) if target_id else None
        if seat_type and seat_type.room_id != room_id:
            raise HTTPException(400, "Không thể chuyển loại ghế sang phòng khác")
        if kind == "PRICE_DELETE":
            # Soft-deleted seats still retain a reference to their original type.
            if db.scalar(
                select(Seat.id).where(Seat.seat_type_id == target_id).limit(1)
            ):
                raise HTTPException(409, "Loại ghế còn được sử dụng")
        elif kind == "PRICE_SET":
            try:
                PriceWrite(
                    room_id=room_id, name=seat_type.name, base_price=body["base_price"]
                )
            except ValidationError as exc:
                raise HTTPException(422, "Giá ghế không hợp lệ") from exc
        else:
            item = PriceWrite.model_validate(body)
            if item.room_id != room_id:
                raise HTTPException(400, "Sai phòng của loại ghế")
            duplicate = select(SeatType.id).where(
                SeatType.room_id == room_id,
                SeatType.name == item.name,
                SeatType.id != (target_id or 0),
            )
            if db.scalar(duplicate) is not None:
                raise HTTPException(409, "Tên loại ghế đã tồn tại")

    elif kind in {"SHOW_CREATE", "SHOW_UPDATE"}:
        item = ShowtimeWrite.model_validate(body)
        if item.room_id != room_id:
            raise HTTPException(409, "Phòng chiếu đã thay đổi")
        if room.status != "ACTIVE":
            raise HTTPException(409, "Phòng không hoạt động")
        if datetime.combine(item.show_date, item.start_time) <= local_now():
            raise HTTPException(400, "Suất chiếu phải ở tương lai")
        overlap = select(Showtime.id).where(
            Showtime.room_id == room_id,
            Showtime.deleted_at.is_(None),
            Showtime.status != "CANCELLED",
            Showtime.show_date == item.show_date,
            Showtime.start_time < item.end_time,
            Showtime.end_time > item.start_time,
            Showtime.id != (target_id or 0),
        )
        if db.scalar(overlap) is not None:
            raise HTTPException(409, "Lịch chiếu bị trùng trong phòng")


def live_seat_count(db, room_id):
    return db.scalar(
        select(func.count())
        .select_from(Seat)
        .where(Seat.room_id == room_id, Seat.deleted_at.is_(None))
    )


def _parse_catalog_date(value):
    if value is None:
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise RemoteFailure(503, "Dữ liệu phim từ Catalog không hợp lệ") from exc
    raise RemoteFailure(503, "Dữ liệu phim từ Catalog không hợp lệ")


def _build_film_snapshot(film, item):
    if not isinstance(film.get("title"), str) or not film["title"]:
        raise RemoteFailure(503, "Dữ liệu phim từ Catalog không hợp lệ")
    catalog_version = film.get("catalog_version")
    if (
        not isinstance(catalog_version, int)
        or isinstance(catalog_version, bool)
        or catalog_version <= 0
    ):
        raise RemoteFailure(503, "Dữ liệu phim từ Catalog không hợp lệ")
    format_ids = film.get("format_ids")
    formats = film.get("formats")
    if (
        not isinstance(format_ids, list)
        or not isinstance(formats, list)
        or len(format_ids) != len(formats)
    ):
        raise RemoteFailure(503, "Dữ liệu phim từ Catalog không hợp lệ")
    try:
        format_map = dict(zip(format_ids, formats))
    except TypeError as exc:
        raise RemoteFailure(503, "Dữ liệu phim từ Catalog không hợp lệ") from exc
    format_name = format_map.get(item.format_id)
    if format_name is not None and not isinstance(format_name, str):
        raise RemoteFailure(503, "Dữ liệu phim từ Catalog không hợp lệ")
    if not format_name:
        raise HTTPException(409, "Phim không hỗ trợ định dạng đã chọn")
    release_date = _parse_catalog_date(film.get("release_date"))
    end_date = _parse_catalog_date(film.get("end_date"))
    if (release_date and item.show_date < release_date) or (
        end_date and item.show_date > end_date
    ):
        raise HTTPException(409, "Ngày chiếu ngoài thời gian phát hành phim")
    duration = film.get("duration_minutes")
    if duration is not None and (
        not isinstance(duration, int) or isinstance(duration, bool)
    ):
        raise RemoteFailure(503, "Dữ liệu phim từ Catalog không hợp lệ")
    minutes = (
        datetime.combine(item.show_date, item.end_time)
        - datetime.combine(item.show_date, item.start_time)
    ).total_seconds() / 60
    if not duration or duration <= 0 or minutes < duration:
        raise HTTPException(409, "Khoảng chiếu phải đủ thời lượng phim")
    try:
        return jsonable_encoder({**film, "format_name": format_name})
    except (ValueError, TypeError) as exc:
        raise RemoteFailure(503, "Dữ liệu phim từ Catalog không hợp lệ") from exc


def _catalog_snapshot(clients, body):
    item = ShowtimeWrite.model_validate(body)
    try:
        films = clients.catalog(
            "POST",
            "/films/batch",
            json={"ids": [item.film_id], "include_retired": False},
        )
    except RemoteFailure as exc:
        if exc.status in {400, 404, 409, 422}:
            raise HTTPException(409, str(exc)) from exc
        raise
    if not isinstance(films, list):
        raise RemoteFailure(503, "Dữ liệu phim từ Catalog không hợp lệ")
    film = next(
        (
            row
            for row in films
            if isinstance(row, dict) and row.get("id") == item.film_id
        ),
        None,
    )
    if film is None:
        raise HTTPException(409, "Phim không tồn tại hoặc đã ngừng hoạt động")
    return _build_film_snapshot(film, item)


@contextmanager
def _configuration_session(engine, *, changing_room_type=False):
    # A shared lock lets independent rooms proceed in parallel and keeps the
    # room type code stable until a snapshot import has been acknowledged.
    suffix = "" if changing_room_type else "_shared"
    params = {"id": ROOM_TYPE_LOCK}
    with engine.connect() as connection, Session(bind=connection) as db:
        price_deadline.limit_lock_wait(db)
        db.execute(text(f"SELECT pg_advisory_lock{suffix}(:id)"), params)
        try:
            yield db
        finally:
            db.rollback()
            if not connection.invalidated:
                db.execute(text(f"SELECT pg_advisory_unlock{suffix}(:id)"), params)
                db.commit()


def _lock_room_rows(db, room_ids):
    for room_id in room_ids:
        price_deadline.limit_lock_wait(db)
        get(db, CinemaRoom, room_id, lock=True, allow_deleted=True)


@contextmanager
def _room_locks(db, room_ids):
    # Session locks cover the durable close and publication commits. Row locks
    # also protect local reads and writes against other Cinema DB transactions.
    acquired = []
    try:
        for room_id in room_ids:
            price_deadline.limit_lock_wait(db)
            params = {"namespace": ROOM_LOCK_NAMESPACE, "id": room_id}
            db.execute(text("SELECT pg_advisory_lock(:namespace, :id)"), params)
            acquired.append(params)
        _lock_room_rows(db, room_ids)
        yield
    finally:
        db.rollback()
        if not db.get_bind().invalidated:
            for params in reversed(acquired):
                db.execute(text("SELECT pg_advisory_unlock(:namespace, :id)"), params)
            db.commit()


def _close_shows(db, clients, shows, room_ids):
    for show in shows:
        price_deadline.remaining()
        # Persist this fencing token before sending it. Later shows keep their
        # current sales state until their own Booking close is attempted.
        show.control_epoch += 1
        show.sales_state = "CLOSING"
        db.commit()
        _lock_room_rows(db, room_ids)
        clients.close(show.id, show.control_epoch)
        show.sales_state = "CLOSED"
        db.commit()
        _lock_room_rows(db, room_ids)


def _check_booking_state(clients, shows, kind, target_id):
    state = None
    seat_edit = kind in {"SEAT_UPDATE", "SEAT_DELETE"}
    for show in shows:
        price_deadline.remaining()
        state = clients.state(show.id, target_id if seat_edit else None)
        if state["is_open"] or (
            state["sales_version"] is not None and state["epoch"] != show.control_epoch
        ):
            raise RemoteFailure(503, "Booking chưa xác nhận đóng bán")
        if state["live_holds"] or state["pending_bookings"]:
            raise HTTPException(409, "Còn hold hoặc đơn đang xử lý")
        if kind in {"SHOW_UPDATE", "SHOW_DELETE"} and state["bookings"]:
            raise HTTPException(409, "Lịch đã có đơn; không thể sửa hoặc xóa")
        if seat_edit and (
            state["seat_references"] or target_id in state.get("booked_seat_ids", [])
        ):
            raise HTTPException(409, "Ghế đã có đơn/vé; không thể sửa hoặc xóa")
    return state


def _new_versions(shows):
    for show in shows:
        show.sales_version += 1
        show.sales_acknowledged = False
        show.sales_state = "CLOSED"


def _sales_snapshot(db, show):
    try:
        return snapshot(db, show, show.sales_version)
    except (ValidationError, TypeError) as exc:
        raise RemoteFailure(503, "Cấu hình bán vé Cinema không hợp lệ") from exc


def _publish(db, clients, show, *, payload=None, digest=None, explicit_open=False):
    price_deadline.remaining()
    payload = payload if payload is not None else _sales_snapshot(db, show)
    wire = payload.model_dump(mode="json")
    if explicit_open and not may_open(payload):
        raise HTTPException(409, "Suất không có cấu hình có thể mở bán")
    if not show.sales_acknowledged:
        price_deadline.remaining()
        show.control_epoch += 1
        db.commit()
        clients.install(wire, show.control_epoch)
        show.sales_acknowledged = True
        db.commit()
    if may_open(payload):
        price_deadline.remaining()
        show.control_epoch += 1
        show.sales_state = "PUBLISHING"
        db.commit()
        if digest is not None and digest != payload.digest():
            clients.open(wire, show.control_epoch, digest=digest)
        else:
            clients.open(wire, show.control_epoch)
        show.sales_state = "OPEN"
        db.commit()
    elif explicit_open:
        raise HTTPException(409, "Suất không còn có thể mở bán")


def _sales_action(db, clients, show, kind, state):
    if not show.sales_version:
        _new_versions([show])
        db.commit()
    payload = _sales_snapshot(db, show)
    digest = (
        state.get("digest") if state["sales_version"] == show.sales_version else None
    )
    if show.sales_acknowledged and state["sales_version"] != show.sales_version:
        show.sales_acknowledged = False
        db.commit()
    if digest is not None and digest != payload.digest():
        if kind == "PUBLISH":
            # An older Cinema release could freeze a payload whose digest is
            # different from the one rebuilt from today's configuration.
            # Publish canonical facts under a new version in that case.
            _new_versions([show])
            db.commit()
            payload = _sales_snapshot(db, show)
            digest = None
        elif not show.sales_acknowledged:
            raise HTTPException(
                409, "Cấu hình cũ không khớp; cần Công bố lại suất chiếu"
            )
    _publish(
        db, clients, show, payload=payload, digest=digest, explicit_open=kind == "OPEN"
    )
    return data(show)


def _apply_mutation(db, kind, body, room_id, target_id, *, room_type, film_snapshot):
    if kind in {"SHOW_CREATE", "SHOW_UPDATE"}:
        item = get(db, Showtime, target_id) if target_id else Showtime()
        for key, value in ShowtimeWrite.model_validate(body).model_dump().items():
            setattr(item, key, value)
        item.catalog_film_snapshot = film_snapshot
    elif kind == "SHOW_DELETE":
        item = get(db, Showtime, target_id)
        item.deleted_at = utcnow()
        item.status = "CANCELLED"
    elif kind.startswith("SEAT"):
        item = get(db, Seat, target_id) if target_id else Seat(room_id=room_id)
        if kind == "SEAT_DELETE":
            item.deleted_at = utcnow()
        else:
            for key, value in SeatWrite.model_validate(body).model_dump().items():
                setattr(item, key, value)
    elif kind.startswith("PRICE"):
        item = get(db, SeatType, target_id) if target_id else SeatType()
        if kind == "PRICE_DELETE":
            db.delete(item)
            return item
        if kind == "PRICE_SET":
            item.base_price = Decimal(str(body["base_price"]))
        else:
            for key, value in PriceWrite.model_validate(body).model_dump().items():
                setattr(item, key, value)
    else:
        item = get(db, CinemaRoom, room_id)
        if kind == "ROOM_DELETE":
            item.deleted_at = utcnow()
        else:
            for key, value in (
                RoomWrite.model_validate(body)
                .model_dump(exclude={"room_type_id"})
                .items()
            ):
                setattr(item, key, value)
            item.room_type_item = room_type
    db.add(item)
    db.flush()
    return item


def _showtime(db, show_id, allow_deleted):
    show = db.get(Showtime, show_id, populate_existing=True)
    if show is None or (show.deleted_at is not None and not allow_deleted):
        raise HTTPException(404, "Không tìm thấy dữ liệu")
    return show


def mutate(engine, clients, kind, body, room_id, target_id, *, allow_deleted=False):
    try:
        with _configuration_session(engine) as db:
            allow_deleted = allow_deleted or kind == "PUBLISH"
            if room_id is None and kind.startswith("PRICE"):
                room_id = get(db, SeatType, target_id).room_id
            targets_show = kind in SALES_ACTIONS or kind in {
                "SHOW_UPDATE",
                "SHOW_DELETE",
            }
            if targets_show:
                current_room = _showtime(db, target_id, allow_deleted).room_id
                room_id = room_id if room_id is not None else current_room
                room_ids = sorted({room_id, current_room})
            else:
                room_ids = [room_id]
            with _room_locks(db, room_ids):
                if targets_show:
                    show = _showtime(db, target_id, allow_deleted)
                    if show.room_id not in room_ids:
                        raise HTTPException(409, "Phòng chiếu đã thay đổi")
                    if kind != "SHOW_UPDATE" and show.room_id != room_id:
                        raise HTTPException(404, "Lịch không thuộc phòng")
                    if kind == "OPEN" and not show.sales_version:
                        raise HTTPException(409, "Suất chưa có cấu hình có thể mở bán")
                    shows = [show]
                elif kind == "SHOW_CREATE":
                    shows = []
                else:
                    shows = room_shows(db, room_id, include_pending_deletions=True)

                room_type = None
                # A deleted show's publication can be replayed even after
                # the room itself has also been soft-deleted.
                if kind != "PUBLISH" or show.deleted_at is None:
                    room_type = validate_local(db, kind, body, room_id, target_id)
                _close_shows(db, clients, shows, room_ids)
                if kind == "CLOSE":
                    return data(show)
                state = _check_booking_state(clients, shows, kind, target_id)
                if kind in SALES_ACTIONS:
                    return _sales_action(db, clients, show, kind, state)

                film_snapshot = None
                if kind in {"SHOW_CREATE", "SHOW_UPDATE"}:
                    film_snapshot = _catalog_snapshot(clients, body)
                price_deadline.remaining()
                item = _apply_mutation(
                    db,
                    kind,
                    body,
                    room_id,
                    target_id,
                    room_type=room_type,
                    film_snapshot=film_snapshot,
                )
                if kind == "SHOW_CREATE":
                    shows = [item]
                _new_versions(shows)
                price_deadline.remaining()
                db.commit()

                try:
                    for show in shows:
                        _publish(db, clients, show)
                except price_deadline.Expired as exc:
                    raise HTTPException(
                        503, "Giá đã được lưu; cần Công bố các suất chưa hoàn tất"
                    ) from exc
                if kind == "PRICE_DELETE":
                    return {"message": "Đã xóa loại ghế"}
                if kind.endswith("_DELETE"):
                    return {"message": "Đã xóa thành công"}
                return data(item)
    except RemoteFailure as exc:
        raise HTTPException(409 if exc.status == 409 else 503, str(exc)) from exc


def update_room_type(engine, clients, room_type_id, body):
    try:
        with _configuration_session(engine, changing_room_type=True) as db:
            item = get(db, RoomType, room_type_id, lock=True)
            if item.code == body.code:
                item.name = body.name
                save_room_type(db, item)
                return data(item)
            if (
                db.scalar(
                    select(RoomType.id).where(
                        func.lower(RoomType.code) == body.code.lower()
                    )
                )
                is not None
            ):
                raise HTTPException(409, "Mã loại phòng đã tồn tại")
            room_ids = list(
                db.scalars(
                    select(CinemaRoom.id)
                    .where(CinemaRoom.room_type_id == room_type_id)
                    .order_by(CinemaRoom.id)
                )
            )
            with _room_locks(db, room_ids):
                shows = [
                    show
                    for room_id in room_ids
                    for show in room_shows(db, room_id, include_pending_deletions=True)
                ]
                _close_shows(db, clients, shows, room_ids)
                _check_booking_state(clients, shows, "ROOM_TYPE_UPDATE", None)
                item.code = body.code
                item.name = body.name
                _new_versions(shows)
                save_room_type(db, item)
                for show in shows:
                    _publish(db, clients, show)
                return data(item)
    except RemoteFailure as exc:
        raise HTTPException(409 if exc.status == 409 else 503, str(exc)) from exc


def read_sales(db, showtime_id):
    """Share the room mutation lock, then reload to reject a concurrent room move."""
    from .contracts import SalesRead
    show = get(db, Showtime, showtime_id)
    room_id = show.room_id
    db.execute(text("SET LOCAL lock_timeout = '5s'"))
    db.execute(text("SELECT pg_advisory_xact_lock_shared(:namespace, :id)"),
               {"namespace": ROOM_LOCK_NAMESPACE, "id": room_id})
    db.expire_all()
    show = get(db, Showtime, showtime_id)
    if show.room_id != room_id:
        raise HTTPException(409, "Phòng chiếu đã thay đổi; vui lòng thử lại")
    payload = snapshot(db, show, max(show.sales_version, 1)).model_dump(mode="json")
    payload.pop("sales_version")
    return SalesRead.model_validate({**payload, "is_open": show.sales_state == "OPEN"})


def list_sales(db, *, film_id=None, theater_id=None, show_date=None, evening=False,
               start_after=None, start_before=None, offset=0, limit=100):
    now = local_now()
    query = select(Showtime.id).join(CinemaRoom, CinemaRoom.id == Showtime.room_id).where(
        Showtime.deleted_at.is_(None), CinemaRoom.deleted_at.is_(None),
        CinemaRoom.status == "ACTIVE", Showtime.status == "ACTIVE", Showtime.sales_state == "OPEN",
        or_(Showtime.show_date > now.date(),
            and_(Showtime.show_date == now.date(), Showtime.start_time > now.time())))
    if film_id is not None:
        query = query.where(Showtime.film_id == film_id)
    if theater_id is not None:
        query = query.where(CinemaRoom.theater_id == theater_id)
    if show_date is not None:
        query = query.where(Showtime.show_date == show_date)
    if evening:
        query = query.where(Showtime.start_time >= time(18))
    if start_after is not None:
        query = query.where(Showtime.start_time >= start_after)
    if start_before is not None:
        query = query.where(Showtime.start_time <= start_before)
    ids = list(db.scalars(query.order_by(Showtime.show_date, Showtime.start_time, Showtime.id)
                          .offset(offset).limit(limit + 1)))
    db.rollback()
    items = []
    for show_id in ids[:limit]:
        try:
            item = read_sales(db, show_id)
            db.rollback()
        except HTTPException as exc:
            db.rollback()
            if exc.status_code == 404:
                continue
            raise
        if item.is_open and may_open(item):
            items.append(item.model_dump(mode="json"))
    return dict(items=items, has_more=len(ids) > limit,
                next_offset=offset + limit if len(ids) > limit else None)
