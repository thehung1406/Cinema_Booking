from datetime import date, datetime, time
from decimal import Decimal
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

class AdminInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RoomTypeWrite(AdminInput):
    code: str = Field(min_length=1, max_length=30)
    name: str = Field(min_length=1, max_length=50)

    @field_validator("code", mode="before")
    @classmethod
    def normalize_code(cls, value):
        return value.strip().upper() if isinstance(value, str) else value


class RoomTypeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    name: str


class RoomTypePage(BaseModel):
    items: list[RoomTypeRead]
    total: int


class RoomWrite(AdminInput):
    theater_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=50)
    capacity: int = Field(gt=0, le=2000)
    room_type_id: int = Field(gt=0, strict=True)
    status: Literal["ACTIVE", "MAINTENANCE"] = "ACTIVE"


class SeatWrite(AdminInput):
    status: Literal["ACTIVE", "INACTIVE"] = "ACTIVE"
    seat_type_id: int = Field(gt=0)
    seat_name: str = Field(min_length=1, max_length=10, pattern=r"^[A-Za-z]+[1-9][0-9]*$")

    @field_validator("seat_name")
    @classmethod
    def normalize_name(cls, value):
        return value.upper()


class ShowtimeWrite(AdminInput):
    film_id: int = Field(gt=0)
    room_id: int = Field(gt=0)
    format_id: int = Field(gt=0)
    show_date: date
    start_time: time
    end_time: time

    @model_validator(mode="after")
    def interval(self):
        if self.start_time.tzinfo or self.end_time.tzinfo or self.end_time <= self.start_time:
            raise ValueError("Giờ kết thúc phải sau giờ bắt đầu trong cùng ngày (giờ Việt Nam)")
        return self


class PriceWrite(AdminInput):
    room_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=30)
    base_price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class OperationRead(BaseModel):
    operation_id: str
    status: Literal["PENDING", "WAITING", "RETRY", "NEEDS_ATTENTION", "DONE", "FAILED"]
    phase: str
    message: str
    room_id: int
    kind: str
    result: dict | None
    created_at: datetime
    updated_at: datetime
    retry_count: int
    next_retry_at: datetime | None
