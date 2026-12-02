"""Booking-owned immutable publication facts; no Cinema ORM/API joins."""
from fastapi import HTTPException
from sqlmodel import select
from .models import Ticket
from .food import FoodService


def booking_detail(db, booking, *, config=None, details=None, foods=None):
    if details is None: details = db.exec(select(Ticket).where(Ticket.booking_id == booking.id).order_by(Ticket.id)).all()
    lines = []
    for row in details:
        lines.append(dict(seat_id=row.seat_id, seat_name=row.seat_name, seat_type=row.seat_type, price=row.price))
    film = booking.catalog_film_snapshot
    return dict(id=booking.id, bookingId=booking.id, userId=booking.user_id, showtimeId=booking.showtime_id,
        bookingDate=booking.booking_date, totalAmount=booking.total_amount, paymentMethod=booking.payment_method,
        paymentStatus=booking.payment_status, bookingStatus=booking.booking_status,
        filmTitle=film["title"], filmImage=film.get("image"), theaterName=booking.theater_name, roomName=booking.room_name,
        showDate=booking.show_date.isoformat(), startTime=booking.start_time.isoformat(), fullName=booking.customer_full_name,
        email=booking.customer_email, phone=booking.customer_phone, seats=lines,
        foodItems=foods if foods is not None else FoodService.for_bookings(db, [booking.id]).get(booking.id, []))


def booking_list(db, bookings):
    if not bookings: return []
    ids=[b.id for b in bookings]
    details={i:[] for i in ids}
    for d in db.exec(select(Ticket).where(Ticket.booking_id.in_(ids)).order_by(Ticket.id)): details[d.booking_id].append(d)
    foods=FoodService.for_bookings(db,ids)
    return [booking_detail(db,b,details=details[b.id],foods=foods.get(b.id,[])) for b in bookings]
