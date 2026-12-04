"""HTTP routes and request dependencies for this owner. App lifecycle stays in main."""

from datetime import date, datetime, time

from zoneinfo import ZoneInfo

from anyio import fail_after
from fastapi import Depends, Header, HTTPException, Query, Request

from fastapi.responses import JSONResponse

from pydantic import BaseModel, Field

from sqlalchemy import select, func, or_, text

from sqlalchemy.exc import SQLAlchemyError

from sqlalchemy.orm import Session, selectinload

from cinema_platform.auth import AuthError, require_service_caller

from ..models import Theater, CinemaRoom, RoomType, Seat, SeatType, Showtime

from ..schemas import (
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

from .. import price_deadline, service

from fastapi import APIRouter

SALES_WRITE_RESPONSES = {
    409: {"description": "Cinema or Booking rejected the change"},
    503: {"description": "Cinema could not complete all required sales changes"},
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

    async def price_budget(request: Request):
        with price_deadline.use(price_deadline.resolve(request.headers.get(price_deadline.HEADER))):
            yield

    async def current(authorization: str = Header(default="")):
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "Bearer token required")
        try:
            with fail_after(price_deadline.remaining()):
                return await app.state.auth.introspect(token)
        except TimeoutError as exc:
            raise HTTPException(503, "Hết thời gian xác thực Cinema") from exc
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

    def mutate(kind, body, room_id=None, target_id=None):
        return service.mutate(engine, app.state.clients, kind, body, room_id, target_id)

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
                conn.execute(text("SELECT sales_state FROM showtimes LIMIT 0"))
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
            409: SALES_WRITE_RESPONSES[409],
            503: SALES_WRITE_RESPONSES[503],
        },
        dependencies=[Depends(writes)],
    )
    def update_room_type(
        room_type_id: int,
        body: RoomTypeWrite,
        user=Depends(require("rooms.manage")),
    ):
        return service.update_room_type(engine, app.state.clients, room_type_id, body)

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

    @router.put(
        "/admin/rooms/{room_id}",
        dependencies=[Depends(writes)],
        responses=SALES_WRITE_RESPONSES,
    )
    def update_room(
        room_id: int,
        body: RoomWrite,
        user=Depends(require("rooms.manage")),
    ):
        return mutate("ROOM_UPDATE", body.model_dump(mode="json"), room_id, room_id)

    @router.delete(
        "/admin/rooms/{room_id}",
        dependencies=[Depends(writes)],
        responses=SALES_WRITE_RESPONSES,
    )
    def delete_room(
        room_id: int, user=Depends(require("rooms.manage"))
    ):
        return mutate("ROOM_DELETE", {}, room_id, room_id)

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

    @router.post(
        "/admin/rooms/{room_id}/seats",
        dependencies=[Depends(writes)],
        responses=SALES_WRITE_RESPONSES,
    )
    def create_seat(
        room_id: int,
        body: SeatWrite,
        user=Depends(require("rooms.manage")),
    ):
        return mutate("SEAT_CREATE", body.model_dump(mode="json"), room_id)

    @router.put(
        "/admin/rooms/{room_id}/seats/{seat_id}",
        dependencies=[Depends(writes)],
        responses=SALES_WRITE_RESPONSES,
    )
    def update_seat(
        room_id: int,
        seat_id: int,
        body: SeatWrite,
        user=Depends(require("rooms.manage")),
    ):
        return mutate("SEAT_UPDATE", body.model_dump(mode="json"), room_id, seat_id)

    @router.delete(
        "/admin/rooms/{room_id}/seats/{seat_id}",
        dependencies=[Depends(writes)],
        responses=SALES_WRITE_RESPONSES,
    )
    def delete_seat(
        room_id: int,
        seat_id: int,
        user=Depends(require("rooms.manage")),
    ):
        return mutate("SEAT_DELETE", {}, room_id, seat_id)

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
        query = select(Showtime).where(
            Showtime.deleted_at.is_(None)
        )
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

    @router.post(
        "/admin/showtimes",
        status_code=201,
        dependencies=[Depends(writes)],
        responses=SALES_WRITE_RESPONSES,
    )
    def create_show(
        body: ShowtimeWrite,
        user=Depends(require("showtimes.manage")),
    ):
        return mutate("SHOW_CREATE", body.model_dump(mode="json"), body.room_id)

    @router.put(
        "/admin/showtimes/{showtime_id}",
        dependencies=[Depends(writes)],
        responses=SALES_WRITE_RESPONSES,
    )
    def update_show(
        showtime_id: int,
        body: ShowtimeWrite,
        user=Depends(require("showtimes.manage")),
    ):
        return mutate("SHOW_UPDATE", body.model_dump(mode="json"), body.room_id, showtime_id)

    @router.delete(
        "/admin/showtimes/{showtime_id}",
        dependencies=[Depends(writes)],
        responses=SALES_WRITE_RESPONSES,
    )
    def delete_show(
        showtime_id: int,
        user=Depends(require("showtimes.manage")),
    ):
        return mutate("SHOW_DELETE", {}, target_id=showtime_id)

    @router.post(
        "/admin/showtimes/{showtime_id}/sales/{action}",
        dependencies=[Depends(writes)],
        responses=SALES_WRITE_RESPONSES,
    )
    def sales_action(
        showtime_id: int,
        action: str,
        user=Depends(require("showtimes.manage")),
    ):
        if action not in {"open", "close", "publish"}:
            raise HTTPException(404, "Thao tác không tồn tại")
        return mutate(action.upper(), {}, target_id=showtime_id)

    @router.post('/admin/showtimes/{showtime_id}/seat-inventory/sync', dependencies=[Depends(writes)])
    def sync_show_seats(showtime_id: int, user=Depends(require('showtimes.manage'))):
        return service.repair_seat_inventory(engine, app.state.clients, showtime_id)

    @router.get('/internal/v1/seat-inventories', dependencies=[allow('operator')], include_in_schema=False)
    def seat_inventories(after_id: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=200), db=Depends(database)):
        return service.list_seat_inventories(db, after_id=after_id, limit=limit)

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

    @router.post(
        "/admin/prices",
        dependencies=[Depends(writes), Depends(price_budget)],
        responses=SALES_WRITE_RESPONSES,
    )
    def create_price(
        body: PriceWrite,
        user=Depends(require("seat_types.manage")),
    ):
        return mutate("PRICE_CREATE", body.model_dump(mode="json"), body.room_id)

    @router.put(
        "/admin/prices/{price_id}",
        dependencies=[Depends(writes), Depends(price_budget)],
        responses=SALES_WRITE_RESPONSES,
    )
    def update_price(
        price_id: int,
        body: PriceWrite,
        user=Depends(require("seat_types.manage")),
    ):
        return mutate("PRICE_UPDATE", body.model_dump(mode="json"), target_id=price_id)

    @router.delete(
        "/admin/prices/{price_id}",
        dependencies=[Depends(writes), Depends(price_budget)],
        responses=SALES_WRITE_RESPONSES,
    )
    def delete_price(
        price_id: int, user=Depends(require("seat_types.manage"))
    ):
        return mutate("PRICE_DELETE", {}, target_id=price_id)

    @router.post(
        "/seat-types/",
        dependencies=[Depends(writes), Depends(price_budget)],
        responses=SALES_WRITE_RESPONSES,
    )
    def create_type(
        body: SeatTypeCreate,
        user=Depends(require("seat_types.manage")),
    ):
        return mutate("PRICE_CREATE", body.model_dump(mode="json"), body.room_id)

    @router.put(
        "/seat-types/{price_id}/price",
        dependencies=[Depends(writes), Depends(price_budget)],
        responses=SALES_WRITE_RESPONSES,
    )
    def price_update(
        price_id: int,
        body: SeatTypeUpdatePrice,
        user=Depends(require("seat_types.manage")),
    ):
        return mutate("PRICE_SET", body.model_dump(mode="json"), target_id=price_id)

    @router.delete(
        "/seat-types/{price_id}",
        dependencies=[Depends(writes), Depends(price_budget)],
        responses=SALES_WRITE_RESPONSES,
    )
    def type_delete(
        price_id: int, user=Depends(require("seat_types.manage"))
    ):
        return mutate("PRICE_DELETE", {}, target_id=price_id)

    @router.get("/internal/v1/sales", dependencies=[allow("booking", "ai")], include_in_schema=False)
    def sales_list(film_id: int | None = Query(None, gt=0),
                   theater_id: int | None = Query(None, gt=0), show_date: date | None = None,
                   evening: bool = False, start_after: time | None = None, start_before: time | None = None,
                   offset: int = Query(0, ge=0, le=10000), limit: int = Query(100, ge=1, le=200),
                   db=Depends(database)):
        if any(value and value.tzinfo for value in (start_after, start_before)):
            raise HTTPException(422, "Giờ xem phải dùng giờ địa phương")
        if start_after and start_before and start_after > start_before:
            raise HTTPException(422, "Khoảng giờ không hợp lệ")
        return service.list_sales(db, film_id=film_id, theater_id=theater_id, show_date=show_date,
                                  evening=evening, start_after=start_after, start_before=start_before,
                                  offset=offset, limit=limit)

    @router.get("/internal/v1/sales/candidates", dependencies=[allow("booking", "ai")], include_in_schema=False)
    def sales_candidates(theater_id: int | None = Query(None, gt=0), show_date: date | None = None,
                         evening: bool = False, db=Depends(database)):
        return service.candidate_films(db, theater_id=theater_id, show_date=show_date, evening=evening)

    @router.get("/internal/v1/sales/{showtime_id}", dependencies=[allow("booking", "ai")], include_in_schema=False)
    def sales_detail(showtime_id: int, db=Depends(database)):
        return service.read_sales(db, showtime_id).model_dump(mode="json")

    class MatchRequest(BaseModel):
        message: str = Field(max_length=2000)
        name: str = Field(default="", max_length=200)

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
        from difflib import SequenceMatcher
        import re
        import unicodedata

        def folded(s):
            return "".join(
                c
                for c in unicodedata.normalize("NFD", s.lower().replace("đ", "d"))
                if unicodedata.category(c) != "Mn"
            )

        theaters = list(db.scalars(select(Theater).where(Theater.deleted_at.is_(None))))
        message_folded = folded(body.message)
        exact = [
            dict(id=t.id, name=t.name, fuzzy=False)
            for t in theaters
            if len(folded(t.name)) > 2 and folded(t.name) in message_folded
        ]
        if exact:
            return exact
        query = folded(body.name).strip()
        if len(query) < 3 or query in {"rap", "cinema", "theater"}:
            return []
        pattern = r"(?<!\w)" + re.escape(query) + r"(?!\w)"
        partial = [dict(id=t.id, name=t.name, fuzzy=False) for t in theaters if re.search(pattern, folded(t.name))]
        if partial:
            return partial
        size = len(query.split())
        scored = []
        for t in theaters:
            target = folded(t.name)
            words = re.findall(r"\w+", target)
            candidates = [target] + ([" ".join(words[i:i + size]) for i in range(len(words) - size + 1)] if 1 <= size <= len(words) else [])
            score = max(SequenceMatcher(None, query, c).ratio() for c in candidates)
            if score >= 0.75:
                scored.append((t.id, t.name, score))
        return [dict(id=tid, name=tname, fuzzy=True) for tid, tname, _ in sorted(scored, key=lambda x: -x[2])][:5]

    @router.get("/internal/v1/reports/summary", dependencies=[allow("gateway", "operator")], include_in_schema=False)
    def reports_summary(
        start_date: date,
        end_date: date,
        film_id: int | None = Query(default=None, gt=0),
        theater_id: int | None = Query(default=None, gt=0),
        db=Depends(database),
    ):
        if end_date < start_date or (end_date - start_date).days > 366:
            raise HTTPException(422, "Khoảng báo cáo không quá 367 ngày")
        query = (
            select(Showtime.id, Showtime.room_id, Showtime.film_id, CinemaRoom.theater_id)
            .join(CinemaRoom, CinemaRoom.id == Showtime.room_id)
            .join(Theater, Theater.id == CinemaRoom.theater_id)
            .where(
                Showtime.deleted_at.is_(None),
                Showtime.status != "CANCELLED",
                Showtime.show_date.between(start_date, end_date),
                CinemaRoom.deleted_at.is_(None),
                CinemaRoom.status == "ACTIVE",
                Theater.deleted_at.is_(None),
            )
            .order_by(Showtime.id)
        )
        if film_id is not None:
            query = query.where(Showtime.film_id == film_id)
        if theater_id is not None:
            query = query.where(CinemaRoom.theater_id == theater_id)
        rows = db.execute(query).all()
        room_ids = {row.room_id for row in rows}
        room_active_seats: dict[str, list[int]] = {}
        if room_ids:
            seat_rows = db.execute(
                select(Seat.room_id, Seat.id)
                .where(Seat.room_id.in_(room_ids), Seat.status == "ACTIVE", Seat.deleted_at.is_(None))
                .order_by(Seat.room_id, Seat.id)
            ).all()
            for r_id, s_id in seat_rows:
                room_active_seats.setdefault(str(r_id), []).append(int(s_id))
        return {
            "seat_slots": sum(len(room_active_seats.get(str(row.room_id), ())) for row in rows),
            "film_ids": sorted({int(row.film_id) for row in rows}),
            "room_active_seats": room_active_seats,
            "showtimes": [
                {
                    "showtime_id": int(row.id),
                    "room_id": int(row.room_id),
                    "film_id": int(row.film_id),
                    "theater_id": int(row.theater_id),
                }
                for row in rows
            ],
        }

    return router
