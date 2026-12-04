from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, Field
from ..enums import SeatStatusEnum


class HoldSeatRequest(BaseModel):
    """Request để giữ ghế"""
    showtime_id: int = Field(..., description="ID suất chiếu", gt=0)
    seat_ids: List[int] = Field(..., min_length=1, description="Danh sách ID ghế cần giữ")
    require_exact_selection: bool = Field(default=False, description="Chỉ dùng lại lượt giữ có cùng danh sách ghế")


class ReleaseSeatRequest(BaseModel):
    """Request để hủy giữ ghế"""
    showtime_id: int = Field(..., description="ID suất chiếu", gt=0)
    seat_ids: List[int] = Field(..., min_length=1, description="Danh sách ID ghế cần hủy giữ")
    hold_expired_at: Optional[datetime] = Field(default=None, description="Mốc hết hạn của lượt giữ cần hủy")
    hold_token: str = Field(min_length=36, max_length=36)


class SeatStatusResponse(BaseModel):
    """Response trạng thái ghế"""
    seat_id: int
    seat_name: str
    seat_type: str
    price: float
    status: SeatStatusEnum
    hold_expired_at: Optional[datetime] = None
    is_held_by_me: bool = False
    hold_token: Optional[str] = None

    class Config:
        from_attributes = True


class HoldSeatResponse(BaseModel):
    """Response sau khi giữ ghế"""
    seat_id: int
    seat_name: str
    status: SeatStatusEnum
    hold_expired_at: datetime
    hold_token: str

    class Config:
        from_attributes = True


class SeatStatusRead(BaseModel):
    id: int
    seat_name: str
    seat_type: str
    price: float
