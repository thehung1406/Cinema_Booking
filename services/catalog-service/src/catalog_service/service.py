from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4
import httpx
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from .models import Film, Genre, Format, FoodItem, ComboItem, utcnow
from .schemas import ShowtimeReference


_MENU_LOCK_KEY = 78433266


def film_data(film):
    fields = [c.name for c in Film.__table__.columns]
    return {**{key: getattr(film, key) for key in fields}, "genre": film.genre, "formats": film.formats,
            "duration": film.duration, "genre_ids": [g.id for g in film.genre_items],
            "format_ids": [f.id for f in film.format_items]}


def get_film(db, film_id, *, lock=False, include_retired=False):
    query = select(Film).where(Film.id == film_id)
    if lock:
        query = query.with_for_update()
    film = db.scalar(query)
    if film is None or (film.deleted_at is not None and not include_retired):
        raise HTTPException(404, "Phim không tồn tại")
    return film


def save(db):
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Dữ liệu trùng hoặc đang được sử dụng") from None


def film_showtime_references(settings, http, film_id):
    if len(settings.service_key) < 32:
        raise HTTPException(503, "Không thể kiểm tra lịch chiếu từ Cinema")
    try:
        response = http.get(
            f"{settings.cinema_origin}/internal/v1/films/{film_id}/showtimes/references",
            headers={"X-Service-Key": settings.service_key},
        )
    except httpx.RequestError:
        raise HTTPException(503, "Không thể kiểm tra lịch chiếu từ Cinema") from None
    if response.status_code != 200:
        raise HTTPException(503, "Không thể kiểm tra lịch chiếu từ Cinema")
    try:
        payload = response.json()
    except ValueError:
        raise HTTPException(503, "Không thể kiểm tra lịch chiếu từ Cinema") from None
    if not isinstance(payload, dict) or payload.get("film_id") != film_id:
        raise HTTPException(503, "Không thể kiểm tra lịch chiếu từ Cinema")
    raw_references = payload.get("references")
    if not isinstance(raw_references, list):
        raise HTTPException(503, "Không thể kiểm tra lịch chiếu từ Cinema")
    try:
        return [ShowtimeReference.model_validate(item) for item in raw_references]
    except ValidationError:
        raise HTTPException(503, "Không thể kiểm tra lịch chiếu từ Cinema") from None


def film_write(db, body, film_id=None, *, references=None):
    film = get_film(db, film_id, lock=True) if film_id else Film(catalog_version=0)
    genres = list(db.scalars(select(Genre).where(Genre.id.in_(set(body.genre_ids)))))
    formats = list(db.scalars(select(Format).where(Format.id.in_(set(body.format_ids)))))
    if len(genres) != len(set(body.genre_ids)) or len(formats) != len(set(body.format_ids)):
        raise HTTPException(400, "Thể loại hoặc định dạng không tồn tại")
    if film_id:
        for ref in references or []:
            minutes = (datetime.combine(ref.show_date, ref.end_time) - datetime.combine(ref.show_date, ref.start_time)).total_seconds() / 60
            if ref.format_id not in body.format_ids:
                raise HTTPException(409, "Không thể bỏ định dạng đã công bố cho lịch chiếu")
            if ref.status == "ACTIVE" and (not (body.release_date <= ref.show_date <= body.end_date) or minutes < body.duration_minutes):
                raise HTTPException(409, "Phim đã có tham chiếu lịch chiếu không phù hợp thay đổi")
    for key, value in body.model_dump(exclude={"genre_ids", "format_ids"}).items():
        setattr(film, key, value)
    film.genre_items, film.format_items = genres, formats
    film.catalog_version += 1
    db.add(film)
    save(db)
    return film


def retire_film(db, film_id, *, references=None):
    film = get_film(db, film_id, lock=True)
    if references:
        raise HTTPException(409, "Phim đã có lịch chiếu đang hoạt động; không thể ngừng hoạt động")
    film.deleted_at, film.catalog_version = utcnow(), film.catalog_version + 1
    save(db)
    return {"message": "Đã xóa phim"}


def menu(db):
    # Both menu queries use the same snapshot relative to concurrent edits.
    if db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock_shared(:key)"), {"key": _MENU_LOCK_KEY})
    items = list(db.scalars(select(FoodItem).order_by(FoodItem.id)))
    by_id = {item.id: item for item in items}
    parts = {}
    for part in db.scalars(select(ComboItem).order_by(ComboItem.id)):
        parts.setdefault(part.combo_id, []).append(part)
    result = []
    for item in items:
        components = parts.get(item.id, [])
        if not item.is_active:
            continue
        if item.category == "COMBO" and (not components or any(
            p.food_item_id not in by_id or not by_id[p.food_item_id].is_active or
            by_id[p.food_item_id].category == "COMBO" for p in components)):
            continue
        result.append(dict(id=item.id, name=item.name, description=item.description, category=item.category,
            price=item.price, catalog_version=item.catalog_version,
            components=[dict(food_item_id=p.food_item_id, name=by_id[p.food_item_id].name, quantity=p.quantity) for p in components]))
    return result


def quote(db, selections, settings):
    ids = [s.food_item_id for s in selections]
    if len(ids) != len(set(ids)):
        raise HTTPException(400, "Danh sách bỏng, nước và combo bị trùng")
    catalog = {item["id"]: item for item in menu(db)}
    lines, total = [], Decimal("0")
    for selection in selections:
        item = catalog.get(selection.food_item_id)
        if item is None:
            raise HTTPException(409, "Món hoặc combo đã ngừng bán")
        lines.append(dict(food_item_id=item["id"], name=item["name"], category=item["category"],
            quantity=selection.quantity, unit_price=str(item["price"]), catalog_version=item["catalog_version"],
            components=item["components"]))
        total += item["price"] * selection.quantity
    if total >= Decimal("10000000000"):
        raise HTTPException(400, "Tổng quote vượt giới hạn thanh toán")
    return SimpleNamespace(
        id=str(uuid4()),
        version=1,
        lines=lines,
        total=total,
        expires_at=utcnow() + timedelta(seconds=settings.quote_seconds),
    )


def quote_data(row):
    return dict(id=row.id, version=row.version, lines=row.lines, total=str(row.total),
                currency="VND", expires_at=row.expires_at)


def food_write(db, body, food_id=None):
    if db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _MENU_LOCK_KEY})
    item = db.get(FoodItem, food_id) if food_id else FoodItem(catalog_version=0)
    if item is None:
        raise HTTPException(404, "Món không tồn tại")
    for part in body.components:
        component = db.get(FoodItem, part.food_item_id)
        if component is None or component.id == food_id or component.category == "COMBO" or not component.is_active:
            raise HTTPException(400, "Thành phần combo phải là món đang bán")
    if food_id and body.category == "COMBO" and db.scalar(select(ComboItem.id).where(ComboItem.food_item_id == food_id).limit(1)):
        raise HTTPException(409, "Không thể đổi thành combo khi món là thành phần combo khác")
    for key, value in body.model_dump(exclude={"components"}).items():
        setattr(item, key, value)
    item.catalog_version += 1
    db.add(item)
    db.flush()
    db.execute(delete(ComboItem).where(ComboItem.combo_id == item.id))
    db.add_all([ComboItem(combo_id=item.id, food_item_id=p.food_item_id, quantity=p.quantity) for p in body.components])
    save(db)
    return {"id": item.id, "catalog_version": item.catalog_version}
