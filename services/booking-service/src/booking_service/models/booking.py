from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Optional
from sqlalchemy import CheckConstraint, Column, DateTime, Index, JSON, Numeric, String, text, UniqueConstraint
from sqlmodel import Field

from .base import Model


class Booking(Model, table=True):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("total_amount > 0", name="ck_booking_total_positive"),
        UniqueConstraint("user_id", "idempotency_key", name="uq_booking_user_idempotency"),
        Index("uq_booking_accepted_payment_id", "accepted_payment_id", unique=True, postgresql_where=text("accepted_payment_id IS NOT NULL")),
        Index("ix_bookings_user_date", "user_id", text("booking_date DESC")),
        Index(
            "uq_pending_user_show_booking",
            "user_id",
            "showtime_id",
            unique=True,
            postgresql_where=text("booking_status = 'PENDING'"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)

    user_id: int = Field(index=True)
    customer_full_name: Optional[str] = Field(default=None, max_length=100)
    customer_email: Optional[str] = Field(default=None, max_length=100)
    customer_phone: Optional[str] = Field(default=None, max_length=15)
    catalog_film_snapshot: dict = Field(default_factory=dict, sa_column=Column(JSON, nullable=False, server_default="{}"))
    film_id: int
    theater_id: int
    theater_name: str = Field(max_length=100)
    room_name: str = Field(max_length=50)
    show_date: date
    start_time: time
    checkout_digest: str = Field(max_length=64)
    idempotency_key: Optional[str] = Field(default=None, max_length=128)
    request_hash: Optional[str] = Field(default=None, max_length=64)
    accepted_payment_id: Optional[int] = None
    showtime_id: int = Field(index=True)

    booking_date: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), sa_column=Column(DateTime(timezone=True), nullable=False))
    total_amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))

    payment_method: Optional[str] = Field(default=None, max_length=50)
    payment_status: str = Field(default="PENDING", sa_column=Column(String(20), nullable=False, server_default="PENDING"))
    booking_status: str = Field(default="PENDING", sa_column=Column(String(20), nullable=False, server_default="PENDING"))
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), sa_column=Column(DateTime(timezone=True), nullable=False))
    expires_at: datetime = Field(sa_column=Column(DateTime(timezone=True),nullable=False))

    booking_version: int = Field(default=1)
    hold_token: Optional[str] = Field(default=None, max_length=36)
    currency: str = Field(default="VND", max_length=3)
