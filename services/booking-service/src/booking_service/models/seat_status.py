from datetime import datetime, timezone
from typing import Optional
from sqlalchemy import CheckConstraint, Column, DateTime, Index, Integer, String, text
from sqlmodel import Field, UniqueConstraint

from .base import Model as SQLModel


class SeatStatus(SQLModel, table=True):
    __tablename__ = "seat_status"

    __table_args__ = (
        UniqueConstraint("showtime_id", "seat_id", name="uq_seat_showtime"),
        Index("ix_seat_status_showtime_status", "showtime_id", "status"),
        Index("ix_seat_status_hold_expired", "hold_expired_at", postgresql_where=text("status = 'HOLD'")),
        Index("ix_seat_status_hold_owner", "showtime_id", "hold_by_user_id", postgresql_where=text("status = 'HOLD'")),
        CheckConstraint("status IN ('AVAILABLE','HOLD','BOOKED')", name="ck_seat_state"),
        CheckConstraint("(status='HOLD' AND hold_by_user_id IS NOT NULL AND hold_token IS NOT NULL AND hold_expired_at IS NOT NULL AND hold_configuration_digest IS NOT NULL) OR (status<>'HOLD' AND hold_by_user_id IS NULL AND hold_token IS NULL AND hold_expired_at IS NULL AND hold_configuration_digest IS NULL AND hold_attempt_id IS NULL)", name="ck_seat_hold_metadata"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)

    seat_id: int = Field(index=True)
    showtime_id: int = Field(index=True)

    status: str = Field(default="AVAILABLE", sa_column=Column(String(20), nullable=False, server_default="AVAILABLE"))
    # Booking state; physical seat availability is owned by Cinema.
    hold_by_user_id: Optional[int] = None
    hold_token: Optional[str] = Field(default=None, max_length=36)
    hold_expired_at: Optional[datetime] = Field(default=None, sa_column=Column(DateTime(timezone=True)))
    hold_configuration_digest: Optional[str] = Field(default=None, max_length=64)
    hold_attempt_id: Optional[str] = Field(default=None, max_length=36)

    version: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
