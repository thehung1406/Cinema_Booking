from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError
from sqlalchemy import select, func, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from .models import Theater, CinemaRoom, RoomType, SeatType, Seat, Showtime, Publication, Operation, utcnow
from .contracts import SalesSnapshot, normalize_snapshot
from .schemas import RoomWrite, SeatWrite, PriceWrite, ShowtimeWrite
from .clients import RemoteFailure


RUNNABLE_STATUSES = ("PENDING", "WAITING", "RETRY")
RETRY_DELAYS = (2, 4, 8, 16, 32)
APPLIED_PHASES = {"PUBLISHING"}
PHASE_MESSAGES = {
    "DRAINING": "Đang kiểm tra hold và đơn đang xử lý",
    "APPLYING": "Đang áp dụng thay đổi",
    "PUBLISHING": "Đang công bố cấu hình bán vé",
}


def data(row):
    hidden = {"operation_id", "control_epoch"} if isinstance(row,(CinemaRoom,Seat,Showtime)) else set()
    if isinstance(row,(Seat,Showtime)): hidden.add("deleted_at")
    if isinstance(row, Showtime): hidden.add("catalog_film_snapshot")
    values = {c.name: getattr(row, c.name) for c in row.__table__.columns if c.name not in hidden}
    if isinstance(row, CinemaRoom):
        values["room_type"] = row.room_type
    return jsonable_encoder(values, custom_encoder={Decimal: str})


def get(db, model, item_id, *, lock=False):
    query = select(model).where(model.id == item_id)
    if lock: query = query.with_for_update().execution_options(populate_existing=True)
    item = db.scalar(query)
    if item is None or getattr(item,"deleted_at",None): raise HTTPException(404,"Không tìm thấy dữ liệu")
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
    # Submission and application take this lock before adding a new reference.
    item = get(db, RoomType, room_type_id, lock=True)
    if db.scalar(
        select(CinemaRoom.id).where(CinemaRoom.room_type_id == room_type_id).limit(1)
    ) is not None:
        raise HTTPException(409, "Loại phòng còn được sử dụng")
    if db.scalar(
        select(Operation.id)
        .where(
            Operation.kind == "ROOM_UPDATE",
            Operation.status.in_(RUNNABLE_STATUSES),
            Operation.phase.in_(("CLOSING", "DRAINING", "APPLYING")),
            Operation.payload["room_type_id"].as_string() == str(room_type_id),
        )
        .limit(1)
    ) is not None:
        raise HTTPException(409, "Loại phòng đang được sử dụng trong tác vụ chưa áp dụng")
    db.delete(item)


def room_shows(db, room_id):
    return list(db.scalars(select(Showtime).where(Showtime.room_id==room_id,Showtime.deleted_at.is_(None)).order_by(Showtime.id)))


def snapshot(db, show, version):
    room, theater = get(db,CinemaRoom,show.room_id), None
    theater = get(db,Theater,room.theater_id)
    rows = db.execute(select(Seat,SeatType).join(SeatType,SeatType.id==Seat.seat_type_id)
        .where(Seat.room_id==room.id,Seat.deleted_at.is_(None)).order_by(Seat.id)).all()
    return SalesSnapshot(showtime_id=show.id,sales_version=version,
        film_id=show.film_id,format_id=show.format_id,film=show.catalog_film_snapshot,
        room=dict(id=room.id,theater_id=room.theater_id,name=room.name,capacity=room.capacity,room_type=room.room_type,status=room.status),
        theater=dict(id=theater.id,name=theater.name,address=theater.address,city=theater.city),
        show_date=show.show_date,start_time=show.start_time,end_time=show.end_time,status=show.status,
        seat_count=len(rows),seats=[dict(id=s.id,seat_name=s.seat_name,seat_type_id=t.id,seat_type=t.name,price=t.base_price,status=s.status) for s,t in rows])


def may_open(payload):
    item = SalesSnapshot.model_validate(normalize_snapshot(payload))
    return item.status=="ACTIVE" and item.room.status=="ACTIVE" and any(s.status=="ACTIVE" for s in item.seats) and datetime.combine(item.show_date,item.start_time)>datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).replace(tzinfo=None)


def validate_local(db, kind, body, room_id, target_id):
    room=get(db,CinemaRoom,room_id)
    if kind.startswith("SEAT"):
        if room.status!="ACTIVE": raise HTTPException(409,"Phòng không hoạt động")
        if target_id and get(db,Seat,target_id).room_id!=room_id: raise HTTPException(404,"Ghế không thuộc phòng")
        if kind=="SEAT_DELETE": return
        item=SeatWrite.model_validate(body)
        seat_type=get(db,SeatType,item.seat_type_id)
        if seat_type.room_id!=room_id: raise HTTPException(400,"Loại ghế phải thuộc phòng đang chọn")
        count=db.scalar(select(func.count()).select_from(Seat).where(Seat.room_id==room_id,Seat.deleted_at.is_(None)))
        if not target_id and count>=room.capacity: raise HTTPException(409,"Phòng đã đủ sức chứa")
        if db.scalar(select(Seat.id).where(Seat.room_id==room_id,Seat.seat_name==item.seat_name,Seat.deleted_at.is_(None),Seat.id!=(target_id or 0))):
            raise HTTPException(409,"Vị trí ghế đã tồn tại")
    elif kind=="ROOM_UPDATE":
        try:
            item = RoomWrite.model_validate(body)
        except ValidationError as exc:
            raise HTTPException(422, "Dữ liệu phòng chiếu không hợp lệ") from exc
        get(db, Theater, item.theater_id)
        room_type = get(db, RoomType, item.room_type_id, lock=True)
        count=db.scalar(select(func.count()).select_from(Seat).where(Seat.room_id==room_id,Seat.deleted_at.is_(None)))
        if item.capacity<count: raise HTTPException(409,"Sức chứa không được nhỏ hơn số ghế hiện có")
        if item.theater_id!=room.theater_id and room_shows(db,room_id): raise HTTPException(409,"Phòng đã có lịch; không thể chuyển rạp")
        if db.scalar(select(CinemaRoom.id).where(CinemaRoom.theater_id==item.theater_id,CinemaRoom.name==item.name,CinemaRoom.deleted_at.is_(None),CinemaRoom.id!=room_id)):
            raise HTTPException(409,"Tên phòng đã tồn tại")
        now=datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).replace(tzinfo=None)
        if item.status!="ACTIVE" and any(s.status=="ACTIVE" and datetime.combine(s.show_date,s.end_time)>now for s in room_shows(db,room_id)):
            raise HTTPException(409,"Phòng có lịch chưa kết thúc; cần xử lý lịch trước bảo trì")
        return room_type
    elif kind=="ROOM_DELETE":
        if room_shows(db,room_id): raise HTTPException(409,"Phòng đã có lịch chiếu")
    elif kind.startswith("PRICE"):
        if target_id and get(db,SeatType,target_id).room_id!=room_id: raise HTTPException(400,"Không thể chuyển loại ghế sang phòng khác")
        if kind=="PRICE_DELETE":
            if db.scalar(select(Seat.id).where(Seat.seat_type_id==target_id).limit(1)): raise HTTPException(409,"Loại ghế còn được sử dụng")
        else:
            item=PriceWrite.model_validate(body)
            if item.room_id!=room_id: raise HTTPException(400,"Sai phòng của loại ghế")
            if db.scalar(select(SeatType.id).where(SeatType.room_id==room_id,SeatType.name==item.name,SeatType.id!=(target_id or 0))): raise HTTPException(409,"Tên loại ghế đã tồn tại")
    elif kind in {"SHOW_CREATE","SHOW_UPDATE"}:
        item=ShowtimeWrite.model_validate(body)
        if item.room_id!=room_id: raise HTTPException(409,"Di chuyển lịch sang phòng khác cần tác vụ riêng")
        if room.status!="ACTIVE": raise HTTPException(409,"Phòng không hoạt động")
        if datetime.combine(item.show_date,item.start_time)<=datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).replace(tzinfo=None): raise HTTPException(400,"Suất chiếu phải ở tương lai")
        if db.scalar(select(Showtime.id).where(Showtime.room_id==room_id,Showtime.deleted_at.is_(None),Showtime.status!="CANCELLED",
            Showtime.show_date==item.show_date,Showtime.start_time<item.end_time,Showtime.end_time>item.start_time,Showtime.id!=(target_id or 0))): raise HTTPException(409,"Lịch chiếu bị trùng trong phòng")
    elif kind in {"SHOW_DELETE","OPEN","CLOSE","PUBLISH"}:
        show=get(db,Showtime,target_id)
        if show.room_id!=room_id: raise HTTPException(404,"Lịch không thuộc phòng")
        if kind=="OPEN":
            pub=db.get(Publication,(show.id,show.sales_version))
            if pub is None or not pub.acknowledged or not may_open(pub.snapshot): raise HTTPException(409,"Suất chưa có cấu hình có thể mở bán")


def create_operation(db, kind, body, room_id, target_id, actor_id):
    room_ids={room_id}
    if kind=="SHOW_UPDATE": room_ids.add(get(db,Showtime,target_id).room_id)
    rooms=[get(db,CinemaRoom,i,lock=True) for i in sorted(room_ids)]
    if any(room.operation_id for room in rooms): raise HTTPException(409,"Phòng đang có tác vụ chưa hoàn tất")
    validate_local(db,kind,body,room_id,target_id)
    op=Operation(id=str(uuid4()),room_id=room_id,kind=kind,target_id=target_id,payload=body,
        progress={"rooms":sorted(room_ids)},phase="CLOSING",status="PENDING",message="Đang đóng nhận giữ ghế mới",actor_id=actor_id)
    db.add(op)
    for room in rooms: room.operation_id=op.id
    db.commit()
    return op.id


def next_epoch(db, show, progress, key):
    if key not in progress:
        show.control_epoch+=1; progress[key]=show.control_epoch
    return progress[key]


def start_phase(op, phase, *, status="PENDING"):
    op.phase = phase
    op.status = status
    op.message = PHASE_MESSAGES[phase]
    op.retry_count = 0
    op.next_retry_at = None
    op.updated_at = utcnow()


def release_rooms(db, op):
    db.execute(
        update(CinemaRoom).where(
            CinemaRoom.id.in_(op.progress.get("rooms", [op.room_id])),
            CinemaRoom.operation_id == op.id,
        ).values(operation_id=None)
    )


def reject_unapplied(db, op, message):
    fail(db, op, message)


def park_operation(db, op, message):
    op.status = "NEEDS_ATTENTION"
    op.next_retry_at = None
    op.updated_at = utcnow()
    op.message = message
    db.commit()


def defer_operation(db, op, message, *, manual_bootstrap):
    now = utcnow()
    if manual_bootstrap:
        op.status = "RETRY"
        op.message = message
        op.updated_at = now
        db.commit()
        return
    if op.retry_count < len(RETRY_DELAYS):
        op.next_retry_at = now + timedelta(seconds=RETRY_DELAYS[op.retry_count])
        op.retry_count += 1
        op.status = "RETRY"
        op.message = message
        op.updated_at = now
        db.commit()
    elif op.phase in APPLIED_PHASES:
        park_operation(db, op, message)
    else:
        reject_unapplied(db, op, message)


def requeue_operation(db, op):
    if op.status != "NEEDS_ATTENTION" or op.phase not in APPLIED_PHASES:
        raise HTTPException(409, "Tác vụ chưa ở trạng thái có thể tiếp tục")
    if op.phase in APPLIED_PHASES:
        for room_id in op.progress.get("rooms", [op.room_id]):
            room = db.get(CinemaRoom, room_id)
            if room is None or room.operation_id != op.id:
                raise HTTPException(409, "Tác vụ không còn giữ quyền thay đổi phòng")
    op.status = "RETRY"
    op.message = "Đã xếp lịch tiếp tục tác vụ"
    op.retry_count = 0
    op.next_retry_at = None
    op.updated_at = utcnow()


def publish_show(db, op, show, pub, progress, clients):
    completed_key = f"published:{show.id}"
    if progress.get(completed_key):
        return True
    if not pub.acknowledged:
        epoch = next_epoch(db, show, progress, f"import:{show.id}")
        if isinstance(pub.snapshot, dict) and "catalog_binding_id" in pub.snapshot:
            progress[f"normalized:{show.id}"] = True
        op.progress = dict(progress)
        db.commit()
        clients.install(pub.snapshot, epoch)
        pub.acknowledged = True
        db.commit()
    open_key = f"open:{show.id}"
    expired_close_key = f"expired-close:{show.id}"
    if expired_close_key not in progress and may_open(pub.snapshot):
        epoch = next_epoch(db, show, progress, open_key)
        op.progress = dict(progress)
        db.commit()
        if isinstance(pub.snapshot, dict) and "catalog_binding_id" in pub.snapshot and not progress.get(f"normalized:{show.id}"):
            clients.open(pub.snapshot, epoch, digest=pub.digest)
        else:
            clients.open(pub.snapshot, epoch)
        show.sales_state = "OPEN"
    else:
        if open_key in progress:
            # The old OPEN may have committed before its reply was lost. Booking no
            # longer accepts that OPEN after show start, so fence it with a new CLOSE.
            epoch = next_epoch(db, show, progress, expired_close_key)
            show.sales_state = "CLOSING"
            op.progress = dict(progress)
            db.commit()
            clients.close(show.id, epoch)
        show.sales_state = "CLOSED"
        if op.kind == "OPEN":
            fail(db, op, "Suất không còn có thể mở bán")
            return False
    progress[completed_key] = True
    op.progress = dict(progress)
    db.commit()
    return True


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
    if not isinstance(catalog_version, int) or isinstance(catalog_version, bool) or catalog_version <= 0:
        raise RemoteFailure(503, "Dữ liệu phim từ Catalog không hợp lệ")
    format_ids = film.get("format_ids")
    formats = film.get("formats")
    if not isinstance(format_ids, list) or not isinstance(formats, list) or len(format_ids) != len(formats):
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
    if (release_date and item.show_date < release_date) or (end_date and item.show_date > end_date):
        raise HTTPException(409, "Ngày chiếu ngoài thời gian phát hành phim")
    duration = film.get("duration_minutes")
    if duration is not None and (not isinstance(duration, int) or isinstance(duration, bool)):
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


def execute(engine, op_id, clients, *, manual_bootstrap=False):
    # Session advisory lock survives phase commits and is released on crash.
    from sqlalchemy.orm import Session
    with engine.connect() as lock_conn:
        acquired=lock_conn.execute(text("SELECT pg_try_advisory_lock(hashtextextended(:id,0))"),{"id":op_id}).scalar_one()
        lock_conn.commit()
        if not acquired: return
        try:
            with Session(bind=lock_conn) as db:
                op=db.get(Operation,op_id)
                if op is None or op.status not in RUNNABLE_STATUSES: return
                if not manual_bootstrap and op.next_retry_at and op.next_retry_at > utcnow(): return
                try:
                    progress=dict(op.progress)
                    if op.phase == "CATALOG_FINALIZE":
                        finish(db, op, op.result or {"id": op.target_id, "sales_state": "OPEN"})
                        return
                    if op.phase == "COMPENSATING":
                        fail(db, op, progress.get("failure", op.message or "Tác vụ không thể hoàn tất"))
                        return
                    if "shows" not in progress:
                        shows=[] if op.kind=="SHOW_CREATE" else ([get(db,Showtime,op.target_id)] if op.kind in {"SHOW_UPDATE","SHOW_DELETE","OPEN","CLOSE","PUBLISH"} else room_shows(db,op.room_id))
                        progress["shows"]=[s.id for s in shows]
                        op.progress=progress; db.commit()
                    shows=[db.get(Showtime,i) for i in progress["shows"]]
                    if op.phase=="CLOSING":
                        for show in shows:
                            epoch=next_epoch(db,show,progress,f"close:{show.id}")
                            show.sales_state="CLOSING"; op.progress=dict(progress); db.commit()
                            clients.close(show.id,epoch)
                            show.sales_state="CLOSED"; db.commit()
                        if op.kind=="CLOSE":
                            finish(db,op,{"id":op.target_id,"sales_state":"CLOSED"}); return
                        start_phase(op, "DRAINING"); db.commit()
                    if op.phase=="DRAINING":
                        if op.kind!="OPEN":
                            for show in shows:
                                state=clients.state(show.id,op.target_id if op.kind.startswith("SEAT") else None)
                                if state["live_holds"] or state["pending_bookings"]:
                                    op.status="WAITING"; op.message="Đang chờ hold hoặc đơn đang xử lý kết thúc"; op.next_retry_at=None; op.updated_at=utcnow(); db.commit(); return
                                if op.kind in {"SHOW_UPDATE","SHOW_DELETE"} and state["bookings"]:
                                    raise HTTPException(409,"Lịch đã có đơn; không thể sửa hoặc xóa")
                                if op.kind in {"SEAT_UPDATE","SEAT_DELETE"} and (state["seat_references"] or op.target_id in state.get("booked_seat_ids",[])):
                                    raise HTTPException(409,"Ghế đã có đơn/vé; không thể sửa hoặc xóa")
                        start_phase(op, "APPLYING"); db.commit()
                    if op.phase=="APPLYING":
                        room_type = validate_local(db,op.kind,op.payload,op.room_id,op.target_id)
                        if op.kind in {"SHOW_CREATE","SHOW_UPDATE"}:
                            item = ShowtimeWrite.model_validate(op.payload)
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
                                (f for f in films if isinstance(f, dict) and f.get("id") == item.film_id),
                                None,
                            )
                            if film is None:
                                raise HTTPException(409, "Phim không tồn tại hoặc đã ngừng hoạt động")
                            progress["film_snapshot"] = _build_film_snapshot(film, item)
                        result=apply_mutation(db,op,progress,room_type=room_type)
                        op.result=jsonable_encoder(result); op.progress=dict(progress)
                        start_phase(op, "PUBLISHING")
                        shows=[s for s in room_shows(db,op.room_id)] if op.kind not in {"SHOW_CREATE","SHOW_UPDATE","SHOW_DELETE","OPEN","PUBLISH"} else [db.get(Showtime,op.target_id)]
                        progress=dict(op.progress); progress["shows"]=[s.id for s in shows]
                        for show in shows:
                            if op.kind=="OPEN": continue
                            version=show.sales_version+1
                            published=snapshot(db,show,version)
                            db.add(Publication(showtime_id=show.id,sales_version=version,digest=published.digest(),snapshot=published.model_dump(mode="json")))
                            show.sales_version=version; show.sales_state="PUBLISHING"
                        op.progress=dict(progress); db.commit()
                    if op.phase=="PUBLISHING":
                        progress=dict(op.progress)
                        for show_id in progress["shows"]:
                            show=db.get(Showtime,show_id)
                            pub=db.get(Publication,(show.id,show.sales_version))
                            if pub is None: raise RemoteFailure(503,"Chưa có cấu hình công bố")
                            if not publish_show(db, op, show, pub, progress, clients): return
                        finish(db,op,op.result or {"id":op.target_id,"sales_state":"OPEN"})
                except (HTTPException, RemoteFailure, DBAPIError) as exc:
                    db.rollback()
                    if isinstance(exc, DBAPIError) and exc.connection_invalidated:
                        # The lost connection also lost the advisory lock. The next
                        # worker must read the durable phase before making a decision.
                        raise
                    op = db.get(Operation, op_id, populate_existing=True)
                    if isinstance(exc, HTTPException):
                        message = str(exc.detail)[:500]
                    elif isinstance(exc, RemoteFailure):
                        message = str(exc)[:500]
                    else:
                        message = "Dữ liệu thay đổi; cần kiểm tra tác vụ"
                    if isinstance(exc, (HTTPException, IntegrityError)) and op.phase not in APPLIED_PHASES:
                        reject_unapplied(db, op, message)
                    elif isinstance(exc, IntegrityError) and not manual_bootstrap:
                        park_operation(db, op, message)
                    else:
                        defer_operation(db, op, message, manual_bootstrap=manual_bootstrap)
        finally:
            if not lock_conn.invalidated:
                lock_conn.execute(text("SELECT pg_advisory_unlock(hashtextextended(:id,0))"),{"id":op_id}); lock_conn.commit()


def fail(db,op,message):
    op.status="FAILED"; op.message=message; op.next_retry_at=None; op.updated_at=utcnow()
    release_rooms(db, op)
    db.commit()


def finish(db,op,result):
    if "DELETE" not in op.kind:
        model = Seat if op.kind.startswith("SEAT") else SeatType if op.kind.startswith("PRICE") else CinemaRoom if op.kind.startswith("ROOM") else Showtime
        item=db.get(model,op.target_id or op.room_id)
        if item is not None: result=data(item)
    op.status="DONE"; op.phase="DONE"; op.message="Đã hoàn tất và xác nhận cấu hình bán vé"; op.result=result; op.retry_count=0; op.next_retry_at=None; op.updated_at=utcnow()
    release_rooms(db, op)
    db.commit()


def apply_mutation(db,op,progress,*,room_type):
    kind, body, target=op.kind,op.payload,op.target_id
    if kind in {"SHOW_CREATE","SHOW_UPDATE"}:
        item=get(db,Showtime,target) if target else Showtime()
        for key,value in ShowtimeWrite.model_validate(body).model_dump().items(): setattr(item,key,value)
        item.catalog_film_snapshot=progress["film_snapshot"]
        db.add(item); db.flush(); op.target_id=item.id
    elif kind=="SHOW_DELETE":
        item=get(db,Showtime,target); item.deleted_at=utcnow(); item.status="CANCELLED"
    elif kind.startswith("SEAT"):
        item=get(db,Seat,target) if target else Seat(room_id=op.room_id)
        if kind=="SEAT_DELETE":
            item.deleted_at=utcnow(); return {"message":"Đã xóa thành công"}
        else:
            for key,value in SeatWrite.model_validate(body).model_dump().items(): setattr(item,key,value)
        db.add(item); db.flush(); op.target_id=item.id
    elif kind.startswith("PRICE"):
        item=get(db,SeatType,target) if target else SeatType()
        if kind=="PRICE_DELETE":
            # Soft-deleted physical seats still retain their historical type.
            if db.scalar(select(Seat.id).where(Seat.seat_type_id==target).limit(1)): raise HTTPException(409,"Loại ghế còn tham chiếu lịch sử")
            result={"message":"Đã xóa loại ghế"}; db.delete(item); return result
        for key,value in PriceWrite.model_validate(body).model_dump().items(): setattr(item,key,value)
        db.add(item); db.flush(); op.target_id=item.id
    elif kind=="ROOM_UPDATE":
        item=get(db,CinemaRoom,op.room_id)
        for key, value in RoomWrite.model_validate(body).model_dump(exclude={"room_type_id"}).items():
            setattr(item, key, value)
        item.room_type_item = room_type
        db.flush()
    elif kind=="ROOM_DELETE":
        item=get(db,CinemaRoom,op.room_id); item.deleted_at=utcnow()
    else: item=get(db,Showtime,target)
    return data(item) if "DELETE" not in kind else {"message":"Đã xóa thành công"}
