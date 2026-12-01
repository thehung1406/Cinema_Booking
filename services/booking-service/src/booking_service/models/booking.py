from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional
from sqlalchemy import CheckConstraint, Column, DateTime, Index, JSON, Numeric, String, text
from sqlmodel import Field

from .base import Model


class Booking(Model, table=True):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("total_amount > 0", name="ck_booking_total_positive"),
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
    sales_version: Optional[int] = None
    food_quote_id: Optional[str] = Field(default=None, max_length=36)
    food_quote_version: Optional[int] = None
    food_quote_expires_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    showtime_id: int = Field(index=True)

    booking_date: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), sa_column=Column(DateTime(timezone=True), nullable=False))
    total_amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))

    payment_method: Optional[str] = Field(default=None, max_length=50)
    payment_status: str = Field(default="PENDING", sa_column=Column(String(20), nullable=False, server_default="PENDING"))
    booking_status: str = Field(default="PENDING", sa_column=Column(String(20), nullable=False, server_default="PENDING"))
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc), sa_column=Column(DateTime(timezone=True), nullable=False))
    expires_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))

    booking_version: int = Field(default=1)
    currency: str = Field(default="VND", max_length=3)


class Checkout(Model, table=True):
    __tablename__ = "checkout_snapshots"
    booking_id: int = Field(primary_key=True, foreign_key="bookings.id", ondelete="RESTRICT")
    booking_version: int = Field(default=1)
    amount: Decimal = Field(sa_column=Column(Numeric(12, 2), nullable=False))
    currency: str = Field(default="VND", max_length=3)
    deadline: datetime = Field(sa_column=Column(DateTime(timezone=True), nullable=False))
    digest: str = Field(max_length=64)
    snapshot: dict = Field(sa_column=Column(JSON, nullable=False))


class Idempotency(Model, table=True):
    __tablename__ = "booking_idempotency"
    user_id: int = Field(primary_key=True)
    key: str = Field(primary_key=True, max_length=128)
    request_hash: str = Field(max_length=64)
    booking_id: int = Field(foreign_key="bookings.id", ondelete="RESTRICT")
    response: dict = Field(sa_column=Column(JSON, nullable=False))
