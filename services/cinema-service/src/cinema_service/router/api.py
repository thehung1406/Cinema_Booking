"""HTTP routes and request dependencies for this owner. App lifecycle stays in main."""

from datetime import date, datetime

from zoneinfo import ZoneInfo

from fastapi import Depends, Header, HTTPException, Query

from fastapi.responses import JSONResponse

from pydantic import BaseModel, Field

from sqlalchemy import case, select, func, or_, text

from sqlalchemy.exc import SQLAlchemyError

from sqlalchemy.orm import Session, selectinload

from cinema_platform.auth import AuthError, require_service_caller

from ..models import Theater, CinemaRoom, RoomType, Seat, SeatType, Showtime, Operation

from ..schemas import (
    OperationRead,
    RoomTypePage,
    RoomTypeRead,
    RoomTypeWrite,
    RoomWrite,
    SeatWrite,
    PriceWrite,
    ShowtimeWrite,
)

from ..public_schemas import (
    TheaterRead,
    CinemaRoomRead,
    ShowtimeRead,
    ShowtimeDetailRead,
    SeatTypeRead,
    SeatTypeCreate,
    SeatTypeUpdatePrice,
)

from .. import service

from fastapi import APIRouter

PERMISSIONS = {
    "ROOM": "rooms.manage",
    "SEAT": "rooms.manage",
    "PRICE": "seat_types.manage",
    "SHOW": "showtimes.manage",
    "OPEN": "showtimes.manage",
    "CLOSE": "showtimes.manage",
    "PUBLISH": "showtimes.manage",
}

MANAGEMENT = {
    "films.manage",
    "rooms.manage",
    "showtimes.manage",
    "seat_types.manage",
    "users.manage",
    "roles.manage",
    "knowledge.manage",
    "reports.view",
}


def needed(kind):
    return PERMISSIONS[kind.split("_")[0]]


def operation_data(op):
    return dict(
        operation_id=op.id,
        status=op.status,
        phase=op.phase,
        message=op.message,
        room_id=op.room_id,
        kind=op.kind,
        result=op.result,
        created_at=op.created_at,
        updated_at=op.updated_at,
        retry_count=op.retry_count,
        next_retry_at=op.next_retry_at,
    )


def create_router(app, engine, settings, logger):
    router = APIRouter()

    def database():
        with Session(engine) as db:
            yield db

    def writes():
        if not settings.writes_enabled:
            raise HTTPException(503, "Cinema đang chuyển dữ liệu")

    def allow(*callers: str):
        return Depends(require_service_caller(lambda: settings.caller_key_hashes, callers))

    async def current(authorization: str = Header(default="")):
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "Bearer token required")
        try:
            return await app.state.auth.introspect(token)
        except AuthError as exc:
            raise HTTPException(exc.status_code, "Không thể xác thực Cinema") from exc

    def require(permission):
        async def check(user=Depends(current)):
            if permission not in user.permissions:
                raise HTTPException(403, "Bạn không có quyền thực hiện chức năng này")
            return user

        return check

    async def management(user=Depends(current)):
        if not MANAGEMENT.intersection(user.permissions):
            raise HTTPException(403, "Bạn không có quyền truy cập trang quản trị")
        return user

    def submit(db, kind, body, room_id, target_id, user):
        op_id = service.create_operation(
            db, kind, body, room_id, target_id, user.user_id
        )
        return JSONResponse(
            {
                "operation_id": op_id,
                "status": "PENDING",
                "phase": "CLOSING",
                "message": "Đã nhận tác vụ; đang đóng bán và chờ xử lý hold/đơn hiện có",
            },
            status_code=202,
        )

    def page(db, query, offset, limit):
        return {
            "items": [
                service.data(r) for r in db.scalars(query.offset(offset).limit(limit))
            ],
            "total": db.scalar(
                select(func.count()).select_from(query.order_by(None).subquery())
            ),
        }

    @router.get("/health/live")
    def live():
        return {"status": "ok", "service": "cinema"}

    @router.get("/health/ready")
    def ready():
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1 FROM sales_publications LIMIT 0"))
        except SQLAlchemyError:
            return JSONResponse(
                {"status": "not_ready", "service": "cinema"}, status_code=503
            )
        return {"status": "ready", "service": "cinema"}

    @router.get(
        "/internal/v1/migration/state",
        dependencies=[allow("cinema", "operator")],
        include_in_schema=False,
    )
    def migration_state():
        return {"writes_enabled": settings.writes_enabled}

    @router.get(
        "/internal/v1/films/{film_id}/showtimes/references",
        dependencies=[allow("catalog")],
        include_in_schema=False,
    )
    def film_showtime_references(film_id: int, db=Depends(database)):
        rows = db.scalars(
            select(Showtime)
            .where(Showtime.film_id == film_id, Showtime.deleted_at.is_(None))
            .order_by(Showtime.id)
        )
        return {
            "film_id": film_id,
            "references": [
                {
                    "showtime_id": s.id,
                    "format_id": s.format_id,
                    "show_date": s.show_date.isoformat(),
                    "start_time": s.start_time.isoformat(),
                    "end_time": s.end_time.isoformat(),
                    "status": s.status,
                }
                for s in rows
            ],
        }

    @router.get("/theaters/", response_model=list[TheaterRead])
    def theaters(
        skip: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        db=Depends(database),
    ):
        return list(
            db.scalars(
                select(Theater)
                .where(Theater.deleted_at.is_(None))
                .order_by(Theater.id)
                .offset(skip)
                .limit(limit)
            )
        )

    @router.get("/theaters/by-film/{film_id}", response_model=list[TheaterRead])
    def theaters_by_film(
        film_id: int, from_date: date | None = None, db=Depends(database)
    ):
        query = (
            select(Theater)
            .join(CinemaRoom, CinemaRoom.theater_id == Theater.id)
            .join(Showtime, Showtime.room_id == CinemaRoom.id)
            .where(
                Showtime.film_id == film_id,
                Showtime.status == "ACTIVE",
                Showtime.deleted_at.is_(None),
                Showtime.sales_state == "OPEN",
                Showtime.show_date
                >= (from_date or datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date()),
                CinemaRoom.deleted_at.is_(None),
                CinemaRoom.status == "ACTIVE",
                Theater.deleted_at.is_(None),
            )
            .distinct()
            .order_by(Theater.name)
        )
        return list(db.scalars(query))

    @router.get("/theaters/{theater_id}", response_model=TheaterRead)
    def theater(theater_id: int, db=Depends(database)):
        return service.get(db, Theater, theater_id)

    @router.get("/cinema-rooms/", response_model=list[CinemaRoomRead])
    def rooms(
        theater_id: int | None = None,
        skip: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        db=Depends(database),
    ):
        query = (
            select(CinemaRoom)
            .options(selectinload(CinemaRoom.room_type_item))
            .where(CinemaRoom.deleted_at.is_(None))
        )
        if theater_id is not None:
            query = query.where(CinemaRoom.theater_id == theater_id)
        return list(db.scalars(query.order_by(CinemaRoom.id).offset(skip).limit(limit)))

    @router.get(
        "/cinema-rooms/theater/{theater_id}", response_model=list[CinemaRoomRead]
    )
    def rooms_by_theater(theater_id: int, db=Depends(database)):
        return list(
            db.scalars(
                select(CinemaRoom)
                .options(selectinload(CinemaRoom.room_type_item))
                .where(
                    CinemaRoom.theater_id == theater_id, CinemaRoom.deleted_at.is_(None)
                )
                .order_by(CinemaRoom.id)
                .limit(50)
            )
        )

    @router.get("/cinema-rooms/{room_id}", response_model=CinemaRoomRead)
    def room(room_id: int, db=Depends(database)):
        return service.get(db, CinemaRoom, room_id)

    @router.get("/seat-types/room/{room_id}", response_model=list[SeatTypeRead])
    def prices_by_room(room_id: int, db=Depends(database)):
        service.get(db, CinemaRoom, room_id)
        return list(
            db.scalars(
                select(SeatType)
                .where(SeatType.room_id == room_id)
                .order_by(SeatType.name)
            )
        )

    @router.get("/showtimes", response_model=list[ShowtimeRead])
    def shows(film_id: int, theater_id: int, date: date, db=Depends(database)):
        return list(
            db.scalars(
                select(Showtime)
                .join(CinemaRoom, CinemaRoom.id == Showtime.room_id)
                .join(Theater, Theater.id == CinemaRoom.theater_id)
                .where(
                    Showtime.film_id == film_id,
                    CinemaRoom.theater_id == theater_id,
                    Showtime.show_date == date,
                    Showtime.status == "ACTIVE",
                    Showtime.deleted_at.is_(None),
                    Showtime.sales_state == "OPEN",
                    CinemaRoom.deleted_at.is_(None),
                    CinemaRoom.status == "ACTIVE",
                    Theater.deleted_at.is_(None),
                )
                .order_by(Showtime.start_time)
            )
        )

    @router.get("/showtimes/{showtime_id}", response_model=ShowtimeDetailRead)
    def show(showtime_id: int, db=Depends(database)):
        s = service.get(db, Showtime, showtime_id)
        r = service.get(db, CinemaRoom, s.room_id)
        t = service.get(db, Theater, r.theater_id)
        f = s.catalog_film_snapshot
        return dict(
            id=s.id,
            show_date=s.show_date,
            start_time=s.start_time,
            end_time=s.end_time,
            format=s.format,
            status=s.status,
            film_id=s.film_id,
            film_title=f["title"],
            image=f.get("image"),
            duration=f.get("duration"),
            language=f.get("language"),
            subtitle=f.get("subtitle"),
            room_id=r.id,
            room_name=r.name,
            theater_id=t.id,
            theater_name=t.name,
            theater_address=t.address,
        )

    @router.get("/admin/catalog")
    def references(user=Depends(management), db=Depends(database)):
        return dict(
            theaters=[
                service.data(t)
                for t in db.scalars(
                    select(Theater)
                    .where(Theater.deleted_at.is_(None))
                    .order_by(Theater.name)
                )
            ],
            rooms=[
                service.data(r)
                for r in db.scalars(
                    select(CinemaRoom)
                    .options(selectinload(CinemaRoom.room_type_item))
                    .where(CinemaRoom.deleted_at.is_(None))
                    .order_by(CinemaRoom.name)
                )
            ],
            room_types=[
                service.data(item)
                for item in db.scalars(select(RoomType).order_by(RoomType.name, RoomType.id))
            ],
        )

    class TheaterWrite(BaseModel):
        name: str = Field(min_length=1, max_length=100)
        address: str = Field(min_length=1, max_length=255)
        city: str = Field(min_length=1, max_length=50)
        image: str | None = Field(default=None, max_length=255)

    @router.post("/admin/theaters", status_code=201, dependencies=[Depends(writes)])
    def create_theater(
        body: TheaterWrite, user=Depends(require("rooms.manage")), db=Depends(database)
    ):
        item = Theater(**body.model_dump())
        db.add(item)
        db.commit()
        return service.data(item)

    @router.get("/admin/room-types", response_model=RoomTypePage)
    def admin_room_types(
        q: str = Query("", max_length=100),
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        user=Depends(require("rooms.manage")),
        db=Depends(database),
    ):
        query = select(RoomType)
        if q := q.strip():
            query = query.where(
                or_(
                    RoomType.code.icontains(q, autoescape=True),
                    RoomType.name.icontains(q, autoescape=True),
                )
            )
        return page(db, query.order_by(RoomType.id), offset, limit)

    @router.post(
        "/admin/room-types",
        status_code=201,
        response_model=RoomTypeRead,
        responses={409: {"description": "Room type code already exists"}},
        dependencies=[Depends(writes)],
    )
    def create_room_type(
        body: RoomTypeWrite, user=Depends(require("rooms.manage")), db=Depends(database)
    ):
        item = RoomType(**body.model_dump())
        service.save_room_type(db, item)
        return item

    @router.put(
        "/admin/room-types/{room_type_id}",
        response_model=RoomTypeRead,
        responses={
            404: {"description": "Room type not found"},
            409: {"description": "Room type code already exists"},
        },
        dependencies=[Depends(writes)],
    )
    def update_room_type(
        room_type_id: int,
        body: RoomTypeWrite,
        user=Depends(require("rooms.manage")),
        db=Depends(database),
    ):
        item = service.get(db, RoomType, room_type_id, lock=True)
        item.code = body.code
        item.name = body.name
        service.save_room_type(db, item)
        return item

    @router.delete(
        "/admin/room-types/{room_type_id}",
        status_code=204,
        responses={
            404: {"description": "Room type not found"},
            409: {"description": "Room type is in use"},
        },
        dependencies=[Depends(writes)],
    )
    def delete_room_type(
        room_type_id: int, user=Depends(require("rooms.manage")), db=Depends(database)
    ):
        service.delete_room_type(db, room_type_id)
        db.commit()

    @router.get("/admin/rooms")
    def admin_rooms(
        q: str = Query("", max_length=100),
        theater_id: int | None = None,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        user=Depends(require("rooms.manage")),
        db=Depends(database),
    ):
        query = (
            select(CinemaRoom)
            .options(selectinload(CinemaRoom.room_type_item))
            .where(CinemaRoom.deleted_at.is_(None))
        )
        if q:
            query = query.where(CinemaRoom.name.icontains(q, autoescape=True))
        if theater_id:
            query = query.where(CinemaRoom.theater_id == theater_id)
        return page(db, query.order_by(CinemaRoom.id), offset, limit)

    @router.post("/admin/rooms", status_code=201, dependencies=[Depends(writes)])
    def create_room(
        body: RoomWrite, user=Depends(require("rooms.manage")), db=Depends(database)
    ):
        service.get(db, Theater, body.theater_id, lock=True)
        room_type = service.get(db, RoomType, body.room_type_id, lock=True)
        item = CinemaRoom(
            **body.model_dump(exclude={"room_type_id"}), room_type_item=room_type
        )
        db.add(item)
        db.commit()
        return service.data(item)

    @router.put("/admin/rooms/{room_id}", dependencies=[Depends(writes)])
    def update_room(
        room_id: int,
        body: RoomWrite,
        user=Depends(require("rooms.manage")),
        db=Depends(database),
    ):
        return submit(
            db, "ROOM_UPDATE", body.model_dump(mode="json"), room_id, room_id, user
        )

    @router.delete("/admin/rooms/{room_id}", dependencies=[Depends(writes)])
    def delete_room(
        room_id: int, user=Depends(require("rooms.manage")), db=Depends(database)
    ):
        return submit(db, "ROOM_DELETE", {}, room_id, room_id, user)

    @router.get("/admin/rooms/{room_id}/seats")
    def seats(
        room_id: int, user=Depends(require("rooms.manage")), db=Depends(database)
    ):
        return {
            "room": service.data(service.get(db, CinemaRoom, room_id)),
            "seats": [
                service.data(s)
                for s in db.scalars(
                    select(Seat)
                    .where(Seat.room_id == room_id, Seat.deleted_at.is_(None))
                    .order_by(Seat.seat_name)
                )
            ],
            "seat_types": [
                service.data(t)
                for t in db.scalars(
                    select(SeatType)
                    .where(SeatType.room_id == room_id)
                    .order_by(SeatType.id)
                )
            ],
        }

    @router.post("/admin/rooms/{room_id}/seats", dependencies=[Depends(writes)])
    def create_seat(
        room_id: int,
        body: SeatWrite,
        user=Depends(require("rooms.manage")),
        db=Depends(database),
    ):
        return submit(
            db, "SEAT_CREATE", body.model_dump(mode="json"), room_id, None, user
        )

    @router.put(
        "/admin/rooms/{room_id}/seats/{seat_id}", dependencies=[Depends(writes)]
    )
    def update_seat(
        room_id: int,
        seat_id: int,
        body: SeatWrite,
        user=Depends(require("rooms.manage")),
        db=Depends(database),
    ):
        return submit(
            db, "SEAT_UPDATE", body.model_dump(mode="json"), room_id, seat_id, user
        )

    @router.delete(
        "/admin/rooms/{room_id}/seats/{seat_id}", dependencies=[Depends(writes)]
    )
    def delete_seat(
        room_id: int,
        seat_id: int,
        user=Depends(require("rooms.manage")),
        db=Depends(database),
    ):
        return submit(db, "SEAT_DELETE", {}, room_id, seat_id, user)

    @router.get("/admin/showtimes")
    def admin_shows(
        film_id: int | None = None,
        room_id: int | None = None,
        show_date: date | None = None,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        user=Depends(require("showtimes.manage")),
        db=Depends(database),
    ):
        query = select(Showtime).where(Showtime.deleted_at.is_(None))
        if film_id:
            query = query.where(Showtime.film_id == film_id)
        if room_id:
            query = query.where(Showtime.room_id == room_id)
        if show_date:
            query = query.where(Showtime.show_date == show_date)
        return page(
            db,
            query.order_by(Showtime.show_date.desc(), Showtime.start_time),
            offset,
            limit,
        )

    @router.post("/admin/showtimes", dependencies=[Depends(writes)])
    def create_show(
        body: ShowtimeWrite,
        user=Depends(require("showtimes.manage")),
        db=Depends(database),
    ):
        return submit(
            db, "SHOW_CREATE", body.model_dump(mode="json"), body.room_id, None, user
        )

    @router.put("/admin/showtimes/{showtime_id}", dependencies=[Depends(writes)])
    def update_show(
        showtime_id: int,
        body: ShowtimeWrite,
        user=Depends(require("showtimes.manage")),
        db=Depends(database),
    ):
        return submit(
            db,
            "SHOW_UPDATE",
            body.model_dump(mode="json"),
            body.room_id,
            showtime_id,
            user,
        )

    @router.delete("/admin/showtimes/{showtime_id}", dependencies=[Depends(writes)])
    def delete_show(
        showtime_id: int,
        user=Depends(require("showtimes.manage")),
        db=Depends(database),
    ):
        return submit(
            db,
            "SHOW_DELETE",
            {},
            service.get(db, Showtime, showtime_id).room_id,
            showtime_id,
            user,
        )

    @router.post(
        "/admin/showtimes/{showtime_id}/sales/{action}", dependencies=[Depends(writes)]
    )
    def sales_action(
        showtime_id: int,
        action: str,
        user=Depends(require("showtimes.manage")),
        db=Depends(database),
    ):
        if action not in {"open", "close", "publish"}:
            raise HTTPException(404, "Thao tác không tồn tại")
        return submit(
            db,
            action.upper(),
            {},
            service.get(db, Showtime, showtime_id).room_id,
            showtime_id,
            user,
        )

    @router.get("/admin/prices")
    def prices(
        room_id: int | None = None,
        q: str = Query("", max_length=30),
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
        user=Depends(require("seat_types.manage")),
        db=Depends(database),
    ):
        query = (
            select(SeatType)
            .join(CinemaRoom, CinemaRoom.id == SeatType.room_id)
            .where(CinemaRoom.deleted_at.is_(None))
        )
        if room_id:
            query = query.where(SeatType.room_id == room_id)
        if q:
            query = query.where(SeatType.name.icontains(q, autoescape=True))
        return page(db, query.order_by(SeatType.room_id, SeatType.id), offset, limit)

    @router.post("/admin/prices", dependencies=[Depends(writes)])
    def create_price(
        body: PriceWrite,
        user=Depends(require("seat_types.manage")),
        db=Depends(database),
    ):
        return submit(
            db, "PRICE_CREATE", body.model_dump(mode="json"), body.room_id, None, user
        )

    @router.put("/admin/prices/{price_id}", dependencies=[Depends(writes)])
    def update_price(
        price_id: int,
        body: PriceWrite,
        user=Depends(require("seat_types.manage")),
        db=Depends(database),
    ):
        return submit(
            db,
            "PRICE_UPDATE",
            body.model_dump(mode="json"),
            service.get(db, SeatType, price_id).room_id,
            price_id,
            user,
        )

    @router.delete("/admin/prices/{price_id}", dependencies=[Depends(writes)])
    def delete_price(
        price_id: int, user=Depends(require("seat_types.manage")), db=Depends(database)
    ):
        return submit(
            db,
            "PRICE_DELETE",
            {},
            service.get(db, SeatType, price_id).room_id,
            price_id,
            user,
        )

    @router.post("/seat-types/", dependencies=[Depends(writes)])
    def create_type(
        body: SeatTypeCreate,
        user=Depends(require("seat_types.manage")),
        db=Depends(database),
    ):
        return submit(
            db,
            "PRICE_CREATE",
            PriceWrite.model_validate(body.model_dump()).model_dump(mode="json"),
            body.room_id,
            None,
            user,
        )

    @router.put("/seat-types/{price_id}/price", dependencies=[Depends(writes)])
    def price_update(
        price_id: int,
        body: SeatTypeUpdatePrice,
        user=Depends(require("seat_types.manage")),
        db=Depends(database),
    ):
        item = service.get(db, SeatType, price_id)
        return submit(
            db,
            "PRICE_UPDATE",
            PriceWrite(
                room_id=item.room_id, name=item.name, base_price=body.base_price
            ).model_dump(mode="json"),
            item.room_id,
            price_id,
            user,
        )

    @router.delete("/seat-types/{price_id}", dependencies=[Depends(writes)])
    def type_delete(
        price_id: int, user=Depends(require("seat_types.manage")), db=Depends(database)
    ):
        return submit(
            db,
            "PRICE_DELETE",
            {},
            service.get(db, SeatType, price_id).room_id,
            price_id,
            user,
        )

    @router.get("/admin/cinema-operations", response_model=dict[str, list[OperationRead]])
    def operations(user=Depends(current), db=Depends(database)):
        allowed = [kind for kind, p in PERMISSIONS.items() if p in user.permissions]
        if not allowed:
            raise HTTPException(403, "Bạn không có quyền xem tác vụ Cinema")
        query = (
            select(Operation)
            .where(func.split_part(Operation.kind, "_", 1).in_(allowed))
            .order_by(
                case((Operation.status == "NEEDS_ATTENTION", 0), else_=1),
                Operation.updated_at.desc(),
                Operation.id,
            )
            .limit(50)
        )
        return {"items": [operation_data(op) for op in db.scalars(query)]}

    @router.get("/admin/cinema-operations/{operation_id}", response_model=OperationRead)
    def operation(operation_id: str, user=Depends(current), db=Depends(database)):
        op = db.get(Operation, operation_id)
        if op is None:
            raise HTTPException(404, "Tác vụ không tồn tại")
        if needed(op.kind) not in user.permissions:
            raise HTTPException(403, "Bạn không có quyền xem tác vụ này")
        return operation_data(op)

    @router.post(
        "/admin/cinema-operations/{operation_id}/retry",
        dependencies=[Depends(writes)],
        response_model=OperationRead,
        responses={
            401: {"description": "Identity authentication required"},
            403: {"description": "Permission required for this operation kind"},
            404: {"description": "Operation not found"},
            409: {"description": "Operation cannot currently be resumed"},
            503: {"description": "Cinema writes or a required service are unavailable"},
        },
    )
    def retry_operation(operation_id: str, user=Depends(current), db=Depends(database)):
        op = db.get(Operation, operation_id, with_for_update=True)
        if op is None:
            raise HTTPException(404, "Tác vụ không tồn tại")
        if needed(op.kind) not in user.permissions:
            raise HTTPException(403, "Bạn không có quyền tiếp tục tác vụ này")
        service.requeue_operation(db, op)
        result = operation_data(op)
        db.commit()
        return result

    class MatchRequest(BaseModel):
        message: str = Field(max_length=2000)

    class TheaterSearch(BaseModel):
        q: str = Field(default="", max_length=200)
        city: str = Field(default="", max_length=100)
        offset: int = Field(default=0, ge=0)
        limit: int = Field(default=20, ge=1, le=100)

    @router.post("/internal/v1/theaters/search", dependencies=[allow("ai")], include_in_schema=False)
    def theater_search(body: TheaterSearch, db=Depends(database)):
        query = select(Theater).where(Theater.deleted_at.is_(None))
        if body.q:
            query = query.where(Theater.name.icontains(body.q, autoescape=True))
        if body.city:
            query = query.where(Theater.city.icontains(body.city, autoescape=True))
        rows = list(db.scalars(query.order_by(Theater.id).offset(body.offset).limit(body.limit+1)))
        return dict(items=[dict(id=t.id, name=t.name, city=t.city, address=t.address) for t in rows[:body.limit]],
                    has_more=len(rows) > body.limit)

    @router.post(
        "/internal/v1/theaters/matches",
        dependencies=[allow("ai")],
        include_in_schema=False,
    )
    def theater_matches(body: MatchRequest, db=Depends(database)):
        import unicodedata

        def folded(s):
            return "".join(
                c
                for c in unicodedata.normalize("NFD", s.lower().replace("đ", "d"))
                if unicodedata.category(c) != "Mn"
            )

        return [
            dict(id=t.id, name=t.name)
            for t in db.scalars(select(Theater).where(Theater.deleted_at.is_(None)))
            if len(folded(t.name)) > 2 and folded(t.name) in folded(body.message)
        ]

    from cinema_platform.reporting import source_router

    router.include_router(
        source_router(engine, lambda: settings.caller_key_hashes, "cinema")
    )
    return router
