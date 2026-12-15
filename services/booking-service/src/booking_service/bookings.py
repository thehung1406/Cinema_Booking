from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import select
from cinema_platform.dberrors import violated_constraint

from .booking_repo import BookingRepository
from .checkout import digest
from .clients import contact
from .food import FoodService
from .models import Booking, SeatStatus, Ticket
from .reservations import expire_show, now, db_now, verify_user_holds
from .seat_inventory import require_inventory

from .sales import configuration, set_lock_timeout
from .schemas.booking import BookingResponse


def _replay(db, user_id, key, request_hash, *, explicit=False):
    old = db.exec(select(Booking).where(Booking.user_id == user_id, Booking.idempotency_key == key)).first()
    if old is None:
        return None
    if old.request_hash != request_hash:
        detail = (
            "Idempotency-Key đã dùng cho yêu cầu khác"
            if explicit
            else "Lượt giữ ghế đã checkout với nội dung khác"
        )
        raise HTTPException(409, detail)
    return creation_response(db, old)


def _ticket_lines(config, ids):
    seats = {seat["id"]: seat for seat in config.snapshot["seats"]}
    return [dict(seat_id=seat_id, seat_name=seats[seat_id]["seat_name"], seat_type=seats[seat_id]["seat_type"], price=Decimal(seats[seat_id]["price"])) for seat_id in ids]


def _amount(request, ticket_lines, food_total):
    total = food_total + sum((line["price"] for line in ticket_lines), Decimal("0"))
    if total <= 0 or total >= Decimal("10000000000") or total != Decimal(str(request.totalAmount)):
        raise HTTPException(400, "Tổng tiền không khớp giá server")
    return total


def _require_holds(db, showtime_id, user_id, ids, configuration_digest, *, hold_token, expected_expires_at=None):
    set_lock_timeout(db)
    expires_at = verify_user_holds(db, showtime_id, user_id, ids, configuration_digest,
        hold_token=hold_token, expected_expires_at=expected_expires_at, require_exact_set=True)
    if expires_at is None:
        raise HTTPException(409, "Ghế không còn được giữ hoặc danh sách ghế không khớp")
    return expires_at


def create(db, request, user_id, key=None):
    if request.userId != user_id:
        raise HTTPException(403, "Không thể đặt vé cho người dùng khác")
    ids = sorted(seat.seat_id for seat in request.seats)
    if len(ids) != len(set(ids)) or not 1 <= len(ids) <= 20:
        raise HTTPException(400, "Danh sách ghế không hợp lệ")
    if key is not None and (not 1 <= len(key) <= 128 or any(not 33 <= ord(char) <= 126 for char in key)):
        raise HTTPException(400, "Idempotency-Key không hợp lệ")
    showtime_id = request.showtimeId
    request_hash = digest(
        dict(
            user_id=user_id,
            showtime_id=showtime_id,
            seats=ids,
            food=sorted((item.food_item_id, item.quantity) for item in request.foodItems),
            amount=format(Decimal(str(request.totalAmount)), ".2f"),
            method=request.paymentMethod,
        )
    )
    if request.holdToken:
        request_hash = digest(dict(request_hash=request_hash, hold_token=request.holdToken))
    failure = None
    config = None
    preflight_expires_at = None
    replay_key = key
    try:
        if key:
            response = _replay(db, user_id, key, request_hash, explicit=True)
            if response is not None:
                return response
        if not request.holdToken:
            raise HTTPException(422, "Checkout mới cần mã lượt giữ ghế")
        replay_key = key or f"hold:{showtime_id}:{request.holdToken}"
        response = _replay(db, user_id, replay_key, request_hash)
        if response is not None:
            return response
        config = configuration(db, showtime_id)
        preflight_expires_at = _require_holds(db, showtime_id, user_id, ids, config.digest(), hold_token=request.holdToken)
        pending = db.exec(
            select(Booking).where(
                Booking.user_id == user_id,
                Booking.showtime_id == showtime_id,
                Booking.booking_status == "PENDING",
            )
        ).first()
        if pending is not None and (pending.expires_at is None or pending.expires_at > db_now(db)):
            raise HTTPException(409, "Bạn đã có đơn đang chờ thanh toán cho suất này")
        booked = db.scalars(
            select(SeatStatus.seat_id).where(
                SeatStatus.showtime_id == showtime_id,
                SeatStatus.seat_id.in_(ids),
                SeatStatus.status == "BOOKED",
            )
        ).first()
        if booked is not None:
            raise HTTPException(409, "Ghế đã được bán")
        preflight_prices = _ticket_lines(config, ids)
    except HTTPException as exc:
        failure = exc
    finally:
        # End the read transaction and release its connection before calling either service.
        db.rollback()

    lines, food_total, customer = [], Decimal("0"), None
    if failure is None:
        try:
            lines, food_total = FoodService.quote(db, request.foodItems)
            _amount(request, preflight_prices, food_total)
            customer = contact(user_id)
        except HTTPException as exc:
            failure = exc

    try:
        return _complete_checkout(
            db,
            request,
            user_id,
            key,
            replay_key,
            request_hash,
            ids,
            preflight_expires_at,
            lines,
            food_total,
            customer,
            failure,
            config,
        )
    finally:
        if db.in_transaction():
            db.rollback()


def _complete_checkout(
    db,
    request,
    user_id,
    key,
    replay_key,
    request_hash,
    ids,
    preflight_expires_at,
    lines,
    food_total,
    customer,
    failure,
    config,
):
    set_lock_timeout(db)
    if key:
        response = _replay(db, user_id, key, request_hash, explicit=True)
        if response is not None:
            return response
    showtime_id = request.showtimeId
    if replay_key:
        response = _replay(db, user_id, replay_key, request_hash)
        if response is not None:
            return response

    expire_show(db, showtime_id)
    db.commit()
    set_lock_timeout(db)
    if replay_key:
        response = _replay(db, user_id, replay_key, request_hash, explicit=bool(key))
        if response is not None:
            return response
    pending = db.exec(
        select(Booking.id).where(
            Booking.user_id == user_id,
            Booking.showtime_id == showtime_id,
            Booking.booking_status == "PENDING",
        )
    ).first()
    if pending is not None:
        raise HTTPException(409, "Bạn đã có đơn đang chờ thanh toán cho suất này")
    if failure is not None:
        raise failure
    require_inventory(db, config)
    if preflight_expires_at <= db_now(db):
        raise HTTPException(409, "Giữ ghế đã hết hạn trong lúc checkout")

    expires_at = _require_holds(
        db, showtime_id,
        user_id,
        ids,
        config.digest(),
        hold_token=request.holdToken,
        expected_expires_at=preflight_expires_at,
    )
    if expires_at <= db_now(db):
        raise HTTPException(409, "Giữ ghế đã hết hạn trong lúc checkout")
    booked = db.scalars(
        select(SeatStatus.seat_id).where(
            SeatStatus.showtime_id == showtime_id,
            SeatStatus.seat_id.in_(ids),
            SeatStatus.status == "BOOKED",
        )
    ).first()
    if booked is not None:
        raise HTTPException(409, "Ghế đã được bán")

    ticket_lines = _ticket_lines(config, ids)
    total = _amount(request, ticket_lines, food_total)
    booking = Booking(
        user_id=user_id,
        hold_token=request.holdToken,
        showtime_id=request.showtimeId,
        film_id=config.film_id, theater_id=config.theater_id,
        theater_name=config.theater.name, room_name=config.room.name,
        show_date=config.show_date, start_time=config.start_time,
        idempotency_key=replay_key, request_hash=request_hash,
        checkout_digest=digest(dict(user_id=user_id, showtime_id=showtime_id,
            configuration=config.snapshot, seats=ticket_lines, foods=lines,
            total=total, expires_at=expires_at, customer=vars(customer))),
        catalog_film_snapshot=config.snapshot["film"],
        total_amount=total,
        payment_method=request.paymentMethod,
        expires_at=expires_at,
        customer_full_name=customer.full_name,
        customer_email=customer.email,
        customer_phone=customer.phone,
    )
    try:
        db.add(booking)
        db.flush()
        for seat in ticket_lines:
            db.add(Ticket(booking_id=booking.id, **seat))
        db.flush()
        FoodService.save(db, booking.id, lines)
        from .events import checkout_event
        checkout_event(db, booking, "CheckoutCreated.v1")
        response = creation_response(db, booking)
        db.commit()
        return response
    except IntegrityError as exc:
        constraint = violated_constraint(exc)
        db.rollback()
        if constraint in {"uq_booking_user_idempotency", "uq_pending_user_show_booking"}:
            if replay_key:
                response = _replay(db, user_id, replay_key, request_hash, explicit=bool(key))
                if response is not None:
                    return response
            if constraint == "uq_pending_user_show_booking":
                raise HTTPException(409, "Bạn đã có đơn đang chờ thanh toán cho suất này") from exc
            raise HTTPException(409, "Yêu cầu trùng lặp đang được xử lý") from exc
        raise


def cancel(db, booking_id, status):
    booking = BookingRepository.get_booking_by_id(db, booking_id, for_update=True)
    if booking is None:
        raise HTTPException(404, "Booking không tồn tại")
    if booking.payment_status == "PAID":
        raise HTTPException(409, "Không thể hủy đơn đã thanh toán")
    if booking.booking_status != "PENDING":
        raise HTTPException(409, "Chỉ có thể hủy đơn đang chờ xử lý")

    from .reservations import release_booking

    booking.booking_status = "CANCELLED"
    booking.payment_status = status
    release_booking(db, booking)
    db.commit()
    return BookingRepository.get_booking_with_details(db, booking.id)


def creation_response(db, booking):
    tickets = db.exec(select(Ticket).where(Ticket.booking_id == booking.id).order_by(Ticket.id)).all()
    response = BookingResponse(bookingId=booking.id, userId=booking.user_id, showtimeId=booking.showtime_id,
        bookingDate=booking.booking_date, totalAmount=booking.total_amount, paymentMethod=booking.payment_method,
        paymentStatus="PENDING", bookingStatus="PENDING", seats=[dict(seat_id=t.seat_id, price=t.price) for t in tickets],
        foodItems=FoodService.for_bookings(db,[booking.id]).get(booking.id,[])).model_dump(mode='json')
    response.update(bookingVersion=booking.booking_version, expiresAt=booking.expires_at.isoformat())
    return response
