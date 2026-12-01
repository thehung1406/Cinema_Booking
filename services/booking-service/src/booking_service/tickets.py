from datetime import datetime, timezone
from secrets import token_urlsafe
from fastapi import HTTPException
from sqlalchemy import update
from sqlmodel import Session, select
from .models import Booking, Ticket


class TicketService:
    @staticmethod
    def issue_for_booking(db: Session, booking: Booking):
        """Runs in the same transaction as payment confirmation; caller locks booking."""
        if booking.payment_status != "PAID" or booking.booking_status != "CONFIRMED":
            raise HTTPException(409, "Chỉ phát hành vé cho đơn đã thanh toán")
        db.flush()
        tickets = db.exec(select(Ticket).where(Ticket.booking_id == booking.id).order_by(Ticket.id)).all()
        if not tickets:
            raise HTTPException(409, "Đơn không có vé để phát hành")
        now_utc = datetime.now(timezone.utc)
        for ticket in tickets:
            if ticket.status == "PENDING":
                ticket.status = "ISSUED"
                ticket.ticket_code = token_urlsafe(32)
                ticket.issued_at = now_utc
        db.flush()

    @staticmethod
    def cancel_pending(db: Session, booking_id: int):
        db.exec(
            update(Ticket)
            .where(Ticket.booking_id == booking_id, Ticket.status == "PENDING")
            .values(status="CANCELLED")
        )

    @staticmethod
    def check_in(db: Session, ticket_code: str):
        from .booking_repo import BookingRepository
        booking_id = db.exec(select(Ticket.booking_id).where(Ticket.ticket_code == ticket_code)).first()
        if booking_id is None:
            raise HTTPException(404, "Vé không tồn tại")
        BookingRepository.get_booking_by_id(db, booking_id, for_update=True)
        result = db.exec(
            update(Ticket)
            .where(Ticket.ticket_code == ticket_code, Ticket.status == "ISSUED")
            .values(status="USED", used_at=datetime.now(timezone.utc))
        )
        if result.rowcount != 1:
            db.rollback()
            ticket = db.exec(select(Ticket).where(Ticket.ticket_code == ticket_code)).first()
            raise HTTPException(409 if ticket else 404, "Vé đã sử dụng, bị hủy hoặc không tồn tại")
        db.commit()
        return db.exec(select(Ticket).where(Ticket.ticket_code == ticket_code)).one()
