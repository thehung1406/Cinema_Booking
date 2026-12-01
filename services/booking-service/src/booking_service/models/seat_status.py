from datetime import datetime, timezone
from typing import Optional
from sqlalchemy import Column, DateTime, Index, Integer, String
from sqlmodel import Field, UniqueConstraint

from .base import Model as SQLModel


class SeatStatus(SQLModel, table=True):
    __tablename__ = "seat_status"

    __table_args__ = (
        UniqueConstraint("showtime_id", "seat_id", name="uq_seat_showtime"),
        Index("ix_seat_status_showtime_status", "showtime_id", "status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)

    seat_id: int = Field(index=True)
    showtime_id: int = Field(index=True)

    status: str = Field(default="AVAILABLE", sa_column=Column(String(20), nullable=False, server_default="AVAILABLE"))
    # AVAILABLE | BOOKED (holds live in Redis)

    version: int = Field(default=0, sa_column=Column(Integer, nullable=False, server_default="0"))
    sales_version: Optional[int] = None

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )
