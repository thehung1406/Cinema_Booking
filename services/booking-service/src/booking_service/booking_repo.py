from sqlmodel import select
from .models import Booking
from .sales import set_lock_timeout
from .history import booking_detail, booking_list


class BookingRepository:
    @staticmethod
    def get_booking_by_id(db, booking_id, for_update=False):
        if for_update:
            set_lock_timeout(db)
            return db.exec(
                select(Booking)
                .where(Booking.id == booking_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).first()
        return db.get(Booking, booking_id)

    @staticmethod
    def get_booking_with_details(db, booking_id):
        booking = db.get(Booking, booking_id)
        return booking_detail(db, booking) if booking else None

    @staticmethod
    def get_user_bookings_with_details(db, user_id, skip=0, limit=50):
        bookings = db.exec(
            select(Booking)
            .where(Booking.user_id == user_id)
            .order_by(Booking.booking_date.desc(), Booking.id.desc())
            .offset(skip)
            .limit(limit)
        ).all()
        return booking_list(db, bookings)
