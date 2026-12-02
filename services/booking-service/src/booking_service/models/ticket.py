from datetime import datetime
from decimal import Decimal
from typing import Optional
from sqlalchemy import CheckConstraint, Column, DateTime, Numeric, UniqueConstraint
from sqlmodel import Field

from .base import Model as SQLModel


class Ticket(SQLModel, table=True):
    __tablename__ = "tickets"
    __table_args__ = (
        UniqueConstraint("booking_id", "seat_id", name="uq_ticket_booking_seat"),
        CheckConstraint("price >= 0", name="ck_ticket_price"),
        CheckConstraint("status IN ('PENDING','ISSUED','USED','CANCELLED')", name="ck_ticket_status"),
        CheckConstraint(
            "(status IN ('ISSUED','USED') AND ticket_code IS NOT NULL AND issued_at IS NOT NULL)"
            " OR (status = 'PENDING' AND ticket_code IS NULL AND issued_at IS NULL)"
            " OR (status = 'CANCELLED' AND (ticket_code IS NULL) = (issued_at IS NULL))",
            name="ck_ticket_issued_code",
        ),
    )
    id: Optional[int] = Field(default=None, primary_key=True)
    booking_id: int = Field(foreign_key="bookings.id", ondelete="RESTRICT", index=True)
    seat_id: int = Field(index=True)
    seat_name: str = Field(max_length=10)
    seat_type: str = Field(max_length=30)
    price: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))
    ticket_code: Optional[str] = Field(default=None, max_length=100, unique=True)
    status: str = Field(default="PENDING", max_length=20)
    issued_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
    used_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True), nullable=True))
