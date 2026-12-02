"""Versioned Cinema → Booking contract; no ORM or cross-store connections."""
from datetime import date, time, datetime
from zoneinfo import ZoneInfo
from decimal import Decimal
from hashlib import sha256
import json
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class SalesSeat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = Field(gt=0)
    seat_name: str = Field(min_length=1, max_length=10)
    seat_type_id: int = Field(gt=0)
    seat_type: str = Field(min_length=1, max_length=30)
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    status: Literal["ACTIVE", "INACTIVE"]


class SalesRoom(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = Field(gt=0)
    theater_id: int = Field(gt=0)
    name: str
    capacity: int = Field(gt=0, le=2000)
    room_type: str | None = None
    status: Literal["ACTIVE", "MAINTENANCE"]


class SalesTheater(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = Field(gt=0)
    name: str
    address: str
    city: str


class _SalesFacts(BaseModel):
    model_config = ConfigDict(extra="forbid")
    showtime_id: int = Field(gt=0)
    film_id: int = Field(gt=0)
    format_id: int = Field(gt=0)
    film: dict
    room: SalesRoom
    theater: SalesTheater
    show_date: date
    start_time: time
    end_time: time
    status: Literal["ACTIVE", "CANCELLED", "COMPLETED"]
    seat_count: int = Field(ge=0, le=2000)
    seats: list[SalesSeat] = Field(max_length=2000)

    @model_validator(mode="after")
    def complete(self):
        if self.film.get("id") != self.film_id or not self.film.get("catalog_version") or self.format_id not in self.film.get("format_ids", []) or not self.film.get("format_name"):
            raise ValueError("Invalid Catalog publication facts")
        if self.room.theater_id != self.theater.id or len(self.seats) > self.room.capacity or len(self.seats) != self.seat_count:
            raise ValueError("Invalid room/theater capacity")
        if len({s.id for s in self.seats}) != len(self.seats) or len({s.seat_name for s in self.seats}) != len(self.seats):
            raise ValueError("Duplicate published seats")
        if self.start_time.tzinfo or self.end_time.tzinfo or self.end_time <= self.start_time:
            raise ValueError("Invalid published interval")
        return self

    def digest(self):
        data = json.dumps(self.model_dump(mode="json"), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return sha256(data.encode()).hexdigest()


class SalesRead(_SalesFacts):
    is_open: bool

    @property
    def accepts_new_booking(self):
        now = datetime.now(ZoneInfo('Asia/Ho_Chi_Minh'))
        return (self.is_open and self.status == 'ACTIVE'
                and datetime.combine(self.show_date, self.start_time) > now.replace(tzinfo=None))

    @model_validator(mode="after")
    def canonical_seats(self):
        self.seats = sorted(self.seats, key=lambda seat: seat.id)
        for seat in self.seats:
            seat.price = seat.price.quantize(Decimal("0.01"))
        return self

    def digest(self):
        data = json.dumps(self.model_dump(mode="json", exclude={"is_open"}),
                          sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return sha256(data.encode()).hexdigest()


    @property
    def snapshot(self): return self.model_dump(mode="json")
    @property
    def id(self): return self.showtime_id
    @property
    def theater_id(self): return self.theater.id
    @property
    def room_id(self): return self.room.id
    @property
    def format(self): return self.film.get("format_name", "")
    @property
    def catalog_film_snapshot(self): return self.film
