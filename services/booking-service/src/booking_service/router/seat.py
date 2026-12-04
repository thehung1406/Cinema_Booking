from datetime import datetime
from typing import Optional
from fastapi import APIRouter, Depends
from ..dependencies import get_current_user, get_optional_current_user, get_session
from ..schemas.seat import HoldSeatRequest, HoldSeatResponse, ReleaseSeatRequest, SeatStatusResponse
from .. import reservations

router = APIRouter(prefix="/seats", tags=["Seats"])


@router.get("/showtime/{showtime_id}", response_model=list[SeatStatusResponse])
def availability(showtime_id: int, db=Depends(get_session), user=Depends(get_optional_current_user)):
    return reservations.availability(db, showtime_id, user.id if user else None)


@router.get("/showtime/{showtime_id}/available-count")
def count(showtime_id: int, db=Depends(get_session)):
    return dict(
        showtime_id=showtime_id,
        available_seats=sum(s["status"] == "AVAILABLE" for s in reservations.availability(db, showtime_id)),
    )


@router.post("/hold", response_model=list[HoldSeatResponse])
def hold(body: HoldSeatRequest, db=Depends(get_session), user=Depends(get_current_user)):
    return reservations.hold(
        db,
        body.showtime_id,
        body.seat_ids,
        user.id,
        require_exact_selection=body.require_exact_selection,
    )


@router.post("/release")
def release(body: ReleaseSeatRequest, db=Depends(get_session), user=Depends(get_current_user)):
    count = reservations.release(
        db,
        body.showtime_id,
        body.seat_ids,
        user.id,
        expected_expires_at=body.hold_expired_at,
        hold_token=body.hold_token,
    )
    return dict(released_seats=count, message=f"Đã hủy giữ {count} ghế")


@router.delete("/showtime/{showtime_id}/cancel-hold")
def cancel(
    showtime_id: int,
    hold_token: str,
    hold_expired_at: Optional[datetime] = None,
    db=Depends(get_session),
    user=Depends(get_current_user),
):
    count = reservations.release(
        db,
        showtime_id,
        [],
        user.id,
        cancel_all=True,
        expected_expires_at=hold_expired_at,
        hold_token=hold_token,
    )
    return dict(showtime_id=showtime_id, cancelled_seats=count, message=f"Đã hủy {count} ghế")
