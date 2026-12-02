from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import logging
from fastapi import HTTPException
import redis
from sqlalchemy import event, text, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from .config import settings
from .models import Booking, SeatStatus
from .sales import configuration, lock_showtime
from .tickets import TicketService

log = logging.getLogger("booking.holds")

_UNAVAILABLE = "Dịch vụ giữ ghế tạm thời không khả dụng"
_REDIS_CLIENTS: dict[str, redis.Redis] = {}


class RedisUnavailableError(RuntimeError):
    pass


HOLD_SCRIPT = """
local user_key = KEYS[1]
local user_id = ARGV[1]
local configuration_digest = ARGV[2]
local now_ms = tonumber(ARGV[3])
local default_exp_ms = ARGV[4]
local default_exp_iso = ARGV[5]
local require_exact = ARGV[6]
local prefix = ARGV[7]

local existing_ver = redis.call('HGET', user_key, 'configuration_digest')
local existing_exp_ms = redis.call('HGET', user_key, 'expires_ms')
local existing_exp_iso = redis.call('HGET', user_key, 'expires_iso')
local existing_seats_str = redis.call('HGET', user_key, 'seats')

local live_seats = {}
local live_set = {}
if existing_seats_str and existing_seats_str ~= '' and existing_exp_ms and tonumber(existing_exp_ms) > now_ms then
    for sid in string.gmatch(existing_seats_str, '[^,]+') do
        local raw = redis.call('GET', prefix .. sid)
        if raw then
            local owner, ver, exp_ms = string.match(raw, '^([^|]+)|([^|]+)|([^|]+)|')
            if owner == user_id and tonumber(exp_ms) > now_ms then
                table.insert(live_seats, sid)
                live_set[sid] = true
            end
        end
    end
end

local use_exp_ms = default_exp_ms
local use_exp_iso = default_exp_iso
if #live_seats > 0 then
    if existing_ver ~= configuration_digest then
        return {'ERR', 'VERSION_MISMATCH'}
    end
    if require_exact == '1' then
        local req_count = #ARGV - 7
        if #live_seats ~= req_count then
            return {'ERR', 'DIFFERENT_SELECTION'}
        end
        for i = 8, #ARGV do
            if not live_set[ARGV[i]] then
                return {'ERR', 'DIFFERENT_SELECTION'}
            end
        end
    end
    use_exp_ms = existing_exp_ms
    use_exp_iso = existing_exp_iso
end

for i = 2, #KEYS do
    local raw = redis.call('GET', KEYS[i])
    if raw then
        local owner, _, exp_ms = string.match(raw, '^([^|]+)|([^|]+)|([^|]+)|')
        if tonumber(exp_ms) > now_ms and owner ~= user_id then
            return {'ERR', 'SEAT_CONFLICT'}
        end
    end
end

local merged_nums = {}
local seen = {}
local added = {}
for _, sid in ipairs(live_seats) do
    if not seen[sid] then
        seen[sid] = true
        table.insert(merged_nums, tonumber(sid))
    end
end
for i = 8, #ARGV do
    local sid = ARGV[i]
    if not seen[sid] then
        seen[sid] = true
        table.insert(merged_nums, tonumber(sid))
        table.insert(added, sid)
    end
end
if #merged_nums > 20 then
    return {'ERR', 'TOO_MANY_SEATS'}
end
table.sort(merged_nums)
local merged_strs = {}
for i, n in ipairs(merged_nums) do
    merged_strs[i] = tostring(n)
end

local val = user_id .. '|' .. configuration_digest .. '|' .. use_exp_ms .. '|' .. use_exp_iso
local exp_num = tonumber(use_exp_ms)
for i = 2, #KEYS do
    redis.call('SET', KEYS[i], val, 'PXAT', exp_num)
end
redis.call('HSET', user_key, 'expires_ms', use_exp_ms, 'expires_iso', use_exp_iso, 'configuration_digest', configuration_digest, 'seats', table.concat(merged_strs, ','))
redis.call('PEXPIREAT', user_key, exp_num)
return {'OK', use_exp_iso, use_exp_ms, table.concat(added, ',')}
"""


RELEASE_SCRIPT = """
local user_key = KEYS[1]
local user_id = ARGV[1]
local expected_exp = ARGV[2]

local released = 0
local removed = {}
for i = 2, #KEYS do
    local raw = redis.call('GET', KEYS[i])
    if raw then
        local owner, _, exp_ms = string.match(raw, '^([^|]+)|([^|]+)|([^|]+)|')
        if owner == user_id and (expected_exp == '' or exp_ms == expected_exp) then
            redis.call('DEL', KEYS[i])
            released = released + 1
            removed[ARGV[i + 1]] = true
        end
    end
end

local seats_str = redis.call('HGET', user_key, 'seats')
local existing_exp = redis.call('HGET', user_key, 'expires_ms')
if seats_str and (expected_exp == '' or existing_exp == expected_exp) then
    local remaining = {}
    for sid in string.gmatch(seats_str, '[^,]+') do
        if not removed[sid] then
            table.insert(remaining, sid)
        end
    end
    if #remaining == 0 then
        redis.call('DEL', user_key)
    else
        redis.call('HSET', user_key, 'seats', table.concat(remaining, ','))
    end
end
return released
"""


def now():
    return datetime.now(timezone.utc)


def _to_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(round(dt.timestamp() * 1000))


def _seat_key(show_id: int, seat_id: int) -> str:
    return f"hold:{show_id}:{seat_id}"


def _user_key(show_id: int, user_id: int) -> str:
    return f"hold_user:{show_id}:{user_id}"


def _parse_hold(raw: str | None):
    if not raw:
        return None
    parts = raw.split("|", 3)
    if len(parts) != 4:
        return None
    owner, version, exp_ms, exp_iso = parts
    return int(owner), version, int(exp_ms), datetime.fromisoformat(exp_iso)


def _redis() -> redis.Redis:
    url = settings.redis_url
    if not url:
        raise RedisUnavailableError(_UNAVAILABLE)
    client = _REDIS_CLIENTS.get(url)
    if client is None:
        client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=3, socket_connect_timeout=3)
        _REDIS_CLIENTS[url] = client
    return client


def ping_redis() -> None:
    try:
        if not _redis().ping():
            raise RedisUnavailableError(_UNAVAILABLE)
    except redis.RedisError as exc:
        raise RedisUnavailableError(_UNAVAILABLE) from exc


def showtime_holds(show_id: int, seat_ids: list[int], *, stamp: datetime | None = None) -> dict[int, tuple[int, int, datetime]]:
    if not seat_ids:
        return {}
    now_ms = _to_ms(stamp or now())
    try:
        values = _redis().mget([_seat_key(show_id, sid) for sid in seat_ids])
    except redis.RedisError as exc:
        raise RedisUnavailableError(_UNAVAILABLE) from exc
    result = {}
    for sid, raw in zip(seat_ids, values):
        parsed = _parse_hold(raw)
        if parsed and parsed[2] > now_ms:
            owner, version, _, exp_dt = parsed
            result[sid] = (owner, version, exp_dt)
    return result


def count_live_holds(show_id: int) -> int:
    try:
        keys = list(_redis().scan_iter(match=f"hold:{show_id}:*", count=200))
        values = _redis().mget(keys) if keys else []
        stamp = _to_ms(now())
        return sum(1 for raw in values if (hold := _parse_hold(raw)) and hold[2] > stamp)
    except redis.RedisError as exc:
        raise RedisUnavailableError(_UNAVAILABLE) from exc


def verify_user_holds(
    show_id: int,
    user_id: int,
    seat_ids: list[int],
    configuration_digest: str | None,
    *,
    expected_expires_at: datetime | None = None,
    require_exact_set: bool = True,
) -> datetime | None:
    """Verify user holds on Redis. Returns hold expires_at or None if invalid/missing; raises RedisUnavailableError on outage."""
    ids = sorted(set(seat_ids))
    if not ids:
        return None
    now_ms = _to_ms(now())
    expected_ms = _to_ms(expected_expires_at) if expected_expires_at is not None else None
    try:
        pipe = _redis().pipeline(transaction=False)
        pipe.hgetall(_user_key(show_id, user_id))
        pipe.mget([_seat_key(show_id, sid) for sid in ids])
        user_meta, values = pipe.execute()
    except redis.RedisError as exc:
        raise RedisUnavailableError(_UNAVAILABLE) from exc

    exp_ms_set = set()
    exp_dt = None
    for raw in values:
        parsed = _parse_hold(raw)
        if not parsed:
            return None
        owner, ver, exp_ms, dt = parsed
        if owner != user_id or (configuration_digest is not None and ver != configuration_digest) or exp_ms <= now_ms:
            return None
        if expected_ms is not None and exp_ms != expected_ms:
            return None
        exp_ms_set.add(exp_ms)
        exp_dt = dt
    if len(exp_ms_set) != 1:
        return None

    if require_exact_set:
        held_str = (user_meta or {}).get("seats", "")
        held_ids = sorted(int(s) for s in held_str.split(",") if s)
        # Reconcile against any stale entries in user_meta.seats? All active seats share exp_ms,
        # and RELEASE_SCRIPT/HOLD_SCRIPT keep user_meta.seats exact while keys are live.
        if held_ids != ids:
            return None
    return exp_dt


def _release_redis(show_id: int, seat_ids: list[int], user_id: int, *, expected_expires_ms: int | None = None) -> int:
    ids = sorted(set(seat_ids))
    if not ids:
        return 0
    keys = [_user_key(show_id, user_id), *(_seat_key(show_id, sid) for sid in ids)]
    exp_arg = str(expected_expires_ms) if expected_expires_ms is not None else ""
    args = [str(user_id), exp_arg, *(str(sid) for sid in ids)]
    try:
        return int(_redis().eval(RELEASE_SCRIPT, len(keys), *keys, *args) or 0)
    except redis.RedisError as exc:
        raise RedisUnavailableError(_UNAVAILABLE) from exc


def schedule_release_after_commit(db, show_id: int, seat_ids: list[int], user_id: int, expected_expires_at: datetime | None) -> None:
    """Release Redis holds only after the owning DB transaction commits."""
    ids = sorted(set(seat_ids))
    if not ids:
        return
    exp_ms = _to_ms(expected_expires_at) if expected_expires_at is not None else None

    def _on_commit(_session):
        try:
            _release_redis(show_id, ids, user_id, expected_expires_ms=exp_ms)
        except Exception as exc:
            log.warning("deferred redis hold release show=%s type=%s", show_id, type(exc).__name__)

    event.listen(db, "after_commit", _on_commit, once=True)


def expire_show(db, show_id: int) -> int:
    lock_showtime(db, show_id)
    stamp = now()
    count = 0
    expired = list(
        db.exec(
            select(Booking)
            .where(Booking.showtime_id == show_id, Booking.booking_status == "PENDING", Booking.expires_at <= stamp)
            .order_by(Booking.id)
            .with_for_update()
        )
    )
    for booking in expired:
        booking.booking_status = "EXPIRED"
        if booking.payment_status == "PENDING":
            booking.payment_status = "FAILED"
        TicketService.cancel_pending(db, booking.id)
        from .events import checkout_event
        checkout_event(db, booking, "BookingExpired.v1")
        count += 1
    db.flush()
    return count


def _pending_booking(db, show_id: int, user_id: int):
    return db.exec(
        select(Booking).where(
            Booking.user_id == user_id,
            Booking.showtime_id == show_id,
            Booking.booking_status == "PENDING",
        )
    ).first()


def hold(db, show_id, seat_ids, user_id, *, require_exact_selection=False):
    ids = sorted(set(seat_ids))
    if len(ids) != len(seat_ids) or not ids or len(ids) > 20 or min(ids) <= 0:
        raise HTTPException(400, "Danh sách ghế không hợp lệ")
    config = configuration(db, show_id, require_open=True)
    if config.status != "ACTIVE" or datetime.combine(config.show_date, config.start_time) <= datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).replace(tzinfo=None):
        raise HTTPException(409, "Suất đã bắt đầu")
    seats = {s["id"]: s for s in config.snapshot["seats"]}
    if any(i not in seats or seats[i]["status"] != "ACTIVE" for i in ids):
        raise HTTPException(409, "Ghế không thể giữ")
    pending = _pending_booking(db, show_id, user_id)
    if pending is not None:
        if pending.expires_at and pending.expires_at <= now():
            expire_show(db, show_id)
            db.commit()
        else:
            raise HTTPException(409, "Bạn đang có đơn chờ thanh toán cho suất này")
    booked = db.scalars(
        select(SeatStatus.seat_id).where(
            SeatStatus.showtime_id == show_id,
            SeatStatus.seat_id.in_(ids),
            SeatStatus.status == "BOOKED",
        )
    ).all()
    if booked:
        raise HTTPException(409, "Ghế đang được giữ hoặc đã bán")

    current_dt = now()
    now_ms = _to_ms(current_dt)
    default_exp_dt = current_dt + timedelta(seconds=settings.hold_seconds)
    default_exp_ms = _to_ms(default_exp_dt)
    keys = [_user_key(show_id, user_id), *(_seat_key(show_id, sid) for sid in ids)]
    args = [
        str(user_id),
        config.digest(),
        str(now_ms),
        str(default_exp_ms),
        default_exp_dt.isoformat(),
        "1" if require_exact_selection else "0",
        f"hold:{show_id}:",
        *(str(sid) for sid in ids),
    ]
    try:
        res = _redis().eval(HOLD_SCRIPT, len(keys), *keys, *args)
    except RedisUnavailableError as exc:
        raise HTTPException(503, _UNAVAILABLE) from exc
    except redis.RedisError as exc:
        raise HTTPException(503, _UNAVAILABLE) from exc

    if not res or res[0] != "OK":
        code = res[1] if res and len(res) > 1 else "SEAT_CONFLICT"
        if code == "TOO_MANY_SEATS":
            raise HTTPException(400, "Tối đa 20 ghế mỗi lượt giữ")
        if code == "DIFFERENT_SELECTION":
            raise HTTPException(409, "Bạn đang giữ nhóm ghế khác. Hãy đổi ghế trước khi chọn lại.")
        if code == "VERSION_MISMATCH":
            raise HTTPException(409, "Lượt giữ thuộc phiên bản bán vé khác")
        raise HTTPException(409, "Ghế đang được giữ hoặc đã bán")

    expires_at = datetime.fromisoformat(res[1])
    expires_ms = int(res[2])
    added_ids = [int(s) for s in res[3].split(",") if s]

    # Read Cinema before taking the Booking lock: Cinema edits call Booking state.
    db.rollback()
    failure = None
    try:
        fresh_cfg = configuration(db, show_id, require_open=True)
        lock_showtime(db,show_id)
        raced = fresh_cfg.digest() != config.digest() or bool(
            db.scalars(
                select(SeatStatus.seat_id).where(
                    SeatStatus.showtime_id == show_id,
                    SeatStatus.seat_id.in_(ids),
                    SeatStatus.status == "BOOKED",
                )
            ).first()
        ) or verify_user_holds(show_id,user_id,ids,config.digest(),
            expected_expires_at=expires_at,require_exact_set=False) is None
    except RedisUnavailableError as exc:
        failure = HTTPException(503,_UNAVAILABLE)
        raced = True
    except HTTPException as exc:
        failure = exc
        raced = True
    finally:
        # A subsequent create may call Cinema on this same Session.
        db.rollback()
    if raced:
        if added_ids:
            try:
                _release_redis(show_id, added_ids, user_id, expected_expires_ms=expires_ms)
            except RedisUnavailableError:
                pass
        if failure is not None:
            raise failure
        raise HTTPException(409, "Ghế đang được giữ hoặc đã bán")

    return [
        dict(seat_id=i, seat_name=seats[i]["seat_name"], status="HOLD", hold_expired_at=expires_at)
        for i in ids
    ]


def release(db, show_id, seat_ids, user_id, *, cancel_all=False, expected_expires_at=None):
    lock_showtime(db, show_id)
    pending = _pending_booking(db, show_id, user_id)
    if pending is not None:
        if pending.expires_at and pending.expires_at <= now():
            expire_show(db, show_id)
        else:
            raise HTTPException(409, "Đơn đang checkout; cần hủy đơn trước")
    exp_ms = _to_ms(expected_expires_at) if expected_expires_at is not None else None
    try:
        client = _redis()
        if cancel_all:
            raw_seats = client.hget(_user_key(show_id, user_id), "seats")
            ids = sorted(int(s) for s in (raw_seats or "").split(",") if s)
        else:
            ids = sorted(set(seat_ids))
        released = _release_redis(show_id, ids, user_id, expected_expires_ms=exp_ms) if ids else 0
    except (RedisUnavailableError, redis.RedisError) as exc:
        db.rollback()
        raise HTTPException(503, _UNAVAILABLE) from exc
    db.commit()
    return released


def availability(db, show_id, user_id=None, *, config=None):
    config = config if config is not None else configuration(db, show_id)
    booked = set(
        db.scalars(
            select(SeatStatus.seat_id).where(
                SeatStatus.showtime_id == show_id,
                SeatStatus.status == "BOOKED",
            )
        )
    )
    all_ids = [seat["id"] for seat in config.snapshot["seats"]]
    try:
        holds = showtime_holds(show_id, all_ids)
    except RedisUnavailableError as exc:
        raise HTTPException(503, _UNAVAILABLE) from exc
    can_sell = (
        config.is_open
        and config.status == "ACTIVE"
        and datetime.combine(config.show_date, config.start_time)
        > datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).replace(tzinfo=None)
    )
    result = []
    for seat in config.snapshot["seats"]:
        sid = seat["id"]
        status = "AVAILABLE" if can_sell and seat["status"] == "ACTIVE" else "UNAVAILABLE"
        deadline = None
        mine = False
        if sid in booked:
            status = "BOOKED"
        elif sid in holds:
            owner, _, deadline = holds[sid]
            status = "HOLD"
            mine = owner == user_id
        result.append(
            dict(
                seat_id=sid,
                seat_name=seat["seat_name"],
                seat_type=seat["seat_type"],
                price=float(seat["price"]),
                status=status,
                hold_expired_at=deadline,
                is_held_by_me=mine,
            )
        )
    return result


def book_seats_optimistic(db, show_id: int, seat_ids: list[int]) -> bool:
    """Transition seats to BOOKED under optimistic version lock + UNIQUE(showtime_id, seat_id)."""
    stamp = now()
    try:
        with db.begin_nested() as savepoint:
            for seat_id in sorted(set(seat_ids)):
                existing = db.exec(
                    select(SeatStatus).where(SeatStatus.showtime_id == show_id, SeatStatus.seat_id == seat_id)
                ).first()
                if existing is not None:
                    if existing.status != "AVAILABLE":
                        savepoint.rollback()
                        return False
                    res = db.exec(
                        update(SeatStatus)
                        .where(
                            SeatStatus.id == existing.id,
                            SeatStatus.status == "AVAILABLE",
                            SeatStatus.version == existing.version,
                        )
                        .values(status="BOOKED", version=existing.version + 1, updated_at=stamp)
                    )
                    if res.rowcount != 1:
                        savepoint.rollback()
                        return False
                    db.expire(existing)
                else:
                    db.add(
                        SeatStatus(
                            showtime_id=show_id,
                            seat_id=seat_id,
                            status="BOOKED",
                            version=1,
                            created_at=stamp,
                            updated_at=stamp,
                        )
                    )
                    db.flush()
            db.flush()
        return True
    except IntegrityError:
        return False


def release_booking(db, booking, _reservation_status=None):
    from .checkout import deadline
    from .models import Ticket
    TicketService.cancel_pending(db, booking.id)
    ids = list(db.exec(select(Ticket.seat_id).where(Ticket.booking_id == booking.id).order_by(Ticket.seat_id)))
    schedule_release_after_commit(db, booking.showtime_id, ids, booking.user_id, deadline(booking))
