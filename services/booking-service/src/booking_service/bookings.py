from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import text
from sqlmodel import select

from .booking_repo import BookingRepository
from .checkout import create_checkout, digest
from .clients import contact
from .food import FoodService
from .models import Booking, BookingDetail, Idempotency, Reservation, SeatStatus
from .reservations import expire_show, now, rows
from .sales import configuration
from .schemas.booking import BookingResponse


def _replay(db, user_id, key, request_hash, *, explicit=False):
    old = db.get(Idempotency, (user_id, key))
    if old is None:
        return None
    if old.request_hash != request_hash:
        detail = ('Idempotency-Key đã dùng cho yêu cầu khác' if explicit
                  else 'Reservation đã checkout với nội dung khác')
        raise HTTPException(409, detail)
    return old.response


def _checkout_reservation(db, showtime_id, user_id, reservation_id, *, lock=False):
    query = select(Reservation).where(Reservation.user_id == user_id, Reservation.showtime_id == showtime_id)
    if reservation_id:
        query = query.where(Reservation.id == reservation_id)
    else:
        query = query.where(Reservation.status.in_(['ACTIVE', 'CHECKOUT']))
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    reservation = db.exec(query).first()
    if reservation is None:
        raise HTTPException(409, 'Sai reservation' if reservation_id else 'Không có reservation đang giữ')
    return reservation


def _reject_existing_booking(db, reservation):
    previous = db.exec(select(Booking.id).where(Booking.reservation_id == reservation.id)).first()
    if previous:
        raise HTTPException(409, 'Reservation đã có đơn; dùng lại Idempotency-Key của yêu cầu trước')


def _require_active_reservation(reservation, config, ids):
    if (reservation.status != 'ACTIVE' or reservation.expires_at <= now()
            or reservation.sales_version != config.sales_version or reservation.seat_ids != ids):
        raise HTTPException(409, 'Reservation hết hạn, đã checkout hoặc danh sách ghế không khớp')


def _require_holds(held, reservation, config, ids):
    stamp = now()
    if len(held) != len(ids) or any(
        seat.status != 'HOLD' or seat.reservation_id != reservation.id
        or seat.hold_by_user_id != reservation.user_id or seat.hold_expired_at is None
        or seat.hold_expired_at <= stamp or seat.sales_version != config.sales_version
        for seat in held
    ):
        raise HTTPException(409, 'Ghế không còn được giữ bởi reservation này')


def _ticket_lines(config, ids):
    seats = {seat['id']: seat for seat in config.snapshot['seats']}
    return [dict(seat_id=seat_id, price=Decimal(seats[seat_id]['price'])) for seat_id in ids]


def _amount(request, ticket_lines, food_total):
    total = food_total + sum((line['price'] for line in ticket_lines), Decimal('0'))
    if total <= 0 or total >= Decimal('10000000000') or total != Decimal(str(request.totalAmount)):
        raise HTTPException(400, 'Tổng tiền không khớp giá server')
    return total


def create(db, request, user_id, key=None):
    if request.userId != user_id:
        raise HTTPException(403, 'Không thể đặt vé cho người dùng khác')
    ids = sorted(seat.seat_id for seat in request.seats)
    if len(ids) != len(set(ids)) or not 1 <= len(ids) <= 20:
        raise HTTPException(400, 'Danh sách ghế không hợp lệ')
    if key is not None and (not 1 <= len(key) <= 128 or any(not 33 <= ord(char) <= 126 for char in key)):
        raise HTTPException(400, 'Idempotency-Key không hợp lệ')
    showtime_id = request.showtimeId
    reservation_id = request.reservationId
    request_hash = digest(dict(
        user_id=user_id, showtime_id=showtime_id, reservation_id=reservation_id, seats=ids,
        food=sorted((item.food_item_id, item.quantity) for item in request.foodItems),
        amount=format(Decimal(str(request.totalAmount)), '.2f'), method=request.paymentMethod,
    ))
    failure = None
    try:
        if key:
            response = _replay(db, user_id, key, request_hash, explicit=True)
            if response is not None:
                return response
        config = configuration(db, showtime_id)
        reservation = _checkout_reservation(db, showtime_id, user_id, reservation_id)
        # Keep the same candidate across the service calls, including for an inferred hold.
        reservation_id = reservation.id
        replay_key = key or 'reservation:' + reservation_id
        response = _replay(db, user_id, replay_key, request_hash)
        if response is not None:
            return response
        _reject_existing_booking(db, reservation)
        _require_active_reservation(reservation, config, ids)
        held = db.exec(select(SeatStatus).where(
            SeatStatus.showtime_id == showtime_id, SeatStatus.seat_id.in_(ids),
        )).all()
        _require_holds(held, reservation, config, ids)
        preflight_prices = _ticket_lines(config, ids)
    except HTTPException as exc:
        failure = exc
    finally:
        # End the read transaction and release its connection before calling either service.
        db.rollback()

    lines, food_total, customer = [], Decimal('0'), None
    if failure is None:
        try:
            lines, food_total = FoodService.quote(db, request.foodItems)
            _amount(request, preflight_prices, food_total)
            customer = contact(user_id)
        except HTTPException as exc:
            failure = exc

    try:
        return _complete_checkout(db, request, user_id, key, request_hash, ids, reservation_id,
                                  lines, food_total, customer, failure)
    finally:
        if db.in_transaction():
            db.rollback()


def _complete_checkout(db, request, user_id, key, request_hash, ids, reservation_id,
                       lines, food_total, customer, failure):
    # The request key lock precedes the show gate. No remote calls occur in this transaction.
    if key:
        db.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key,2))'), {'key': f'{user_id}:{key}'})
        response = _replay(db, user_id, key, request_hash, explicit=True)
        if response is not None:
            return response
    showtime_id = request.showtimeId
    config = configuration(db, showtime_id, lock=True)
    reservation = _checkout_reservation(db, showtime_id, user_id, reservation_id, lock=True)
    replay_key = key or 'reservation:' + reservation.id
    response = _replay(db, user_id, replay_key, request_hash)
    if response is not None:
        return response

    _reject_existing_booking(db, reservation)
    if failure is not None:
        raise failure
    if reservation.expires_at <= now():
        raise HTTPException(409, 'Reservation đã hết hạn trong lúc checkout')
    expire_show(db, showtime_id)
    _require_active_reservation(reservation, config, ids)
    _require_holds(rows(db, showtime_id, ids), reservation, config, ids)
    ticket_lines = _ticket_lines(config, ids)
    total = _amount(request, ticket_lines, food_total)
    if reservation.expires_at <= now():
        raise HTTPException(409, 'Reservation đã hết hạn trong lúc checkout')
    booking=Booking(user_id=user_id,showtime_id=request.showtimeId,reservation_id=reservation.id,sales_version=config.sales_version,
        catalog_film_snapshot=config.snapshot['film'],total_amount=total,payment_method=request.paymentMethod,expires_at=reservation.expires_at,
        customer_full_name=customer.full_name,customer_email=customer.email,customer_phone=customer.phone)
    db.add(booking); db.flush()
    for seat in ticket_lines: db.add(BookingDetail(booking_id=booking.id,**seat))
    db.flush(); FoodService.save(db,booking.id,lines)
    reservation.status='CHECKOUT'; db.flush()
    create_checkout(db,booking)
    from .events import checkout_event
    checkout_event(db,booking,"CheckoutCreated.v1")
    response=BookingResponse(bookingId=booking.id,userId=user_id,showtimeId=booking.showtime_id,bookingDate=booking.booking_date,
        totalAmount=booking.total_amount,paymentMethod=booking.payment_method,paymentStatus=booking.payment_status,bookingStatus=booking.booking_status,
        seats=ticket_lines,foodItems=FoodService.for_bookings(db,[booking.id]).get(booking.id,[])).model_dump(mode='json')
    response.update(reservationId=reservation.id,bookingVersion=1,expiresAt=booking.expires_at.isoformat())
    db.add(Idempotency(user_id=user_id,key=replay_key,request_hash=request_hash,booking_id=booking.id,response=response))
    db.commit(); return response

def cancel(db, booking_id, status):
    booking = BookingRepository.get_booking_by_id(db, booking_id, for_update=True)
    if booking is None:
        raise HTTPException(404, 'Booking không tồn tại')
    if booking.payment_status == 'PAID':
        raise HTTPException(409, 'Không thể hủy đơn đã thanh toán')
    if booking.booking_status != 'PENDING':
        raise HTTPException(409, 'Chỉ có thể hủy đơn đang chờ xử lý')

    from .payments import release_booking

    booking.booking_status = 'CANCELLED'
    booking.payment_status = status
    release_booking(db, booking, 'RELEASED')
    db.commit()
    return BookingRepository.get_booking_with_details(db, booking.id)
