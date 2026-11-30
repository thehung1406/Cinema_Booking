"""Legacy Booking-side VNPay routes. The M9 ownership fence in ADR 0010 returns 410 in service mode."""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlmodel import Session, select
import hashlib
import hmac
import urllib.parse
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import logging

from ..dependencies import get_session
from ..config import settings
from ..dependencies import User
from ..models.payment import Payment
from ..booking_repo import BookingRepository
from ..schemas.payment import (
    VNPayURLRequest,
    VNPayURLResponse,
    VNPayReturnRequest,
    PaymentConfirmResponse,
    VNPayIPNResponse
)
from ..payments import PaymentService
from ..payment_repo import PaymentRepository
from decimal import Decimal
from ..dependencies import get_current_user

logger = logging.getLogger(__name__)
from ..payment_ownership import legacy

def legacy_payment(db:Session=Depends(get_session)): legacy(db)
router = APIRouter(prefix="/payment", tags=["Payment"],dependencies=[Depends(legacy_payment)])


def verify_vnpay_signature(params: dict) -> bool:
    """
    Xác thực chữ ký HMAC-SHA512 của VNPay.
    Lọc bỏ vnp_SecureHash, vnp_SecureHashType và các giá trị rỗng/None.
    Sắp xếp các tham số theo thứ tự alphabet và băm dữ liệu với HASH_SECRET.
    """
    secure_hash = params.get("vnp_SecureHash")
    if not secure_hash:
        return False

    signed_params = {
        key: value
        for key, value in params.items()
        if key.startswith("vnp_")
        and key not in {"vnp_SecureHash", "vnp_SecureHashType"}
        and value is not None
        and str(value) != ""
    }
    sorted_params = sorted(signed_params.items())
    hash_data = "&".join(
        f"{key}={urllib.parse.quote_plus(str(value))}"
        for key, value in sorted_params
    )
    expected_hash = hmac.new(
        settings.hash_secret.encode("utf-8"),
        hash_data.encode("utf-8"),
        hashlib.sha512
    ).hexdigest()
    return hmac.compare_digest(expected_hash.lower(), str(secure_hash).lower())


@router.post("/vnpay-url", response_model=VNPayURLResponse)
def create_vnpay_url(
    request: VNPayURLRequest,
    http_request: Request,
    db: Session = Depends(get_session),
    current_user: User = Depends(get_current_user)
):
    """
    Tạo URL thanh toán VNPay Sandbox với mã checksum HMAC-SHA512.
    Amount, order info và return URL được lấy/derive server-side từ booking.
    """
    booking = BookingRepository.get_booking_by_id(db=db, booking_id=request.bookingId, for_update=True)
    if not booking:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Booking không tồn tại"
        )

    if booking.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền thanh toán booking này"
        )

    if booking.payment_status != "PENDING" or booking.booking_status != "PENDING":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Booking không còn ở trạng thái chờ thanh toán"
        )
    collected_payment = db.exec(select(Payment.id).where(Payment.booking_id == booking.id,
                                                        Payment.status == "PAID")).first()
    if collected_payment is not None:
        raise HTTPException(409, "Giao dịch đã thu tiền; đơn cần được kiểm tra trước khi thanh toán tiếp")

    if not settings.tmn_code or len(settings.hash_secret)<16:
        raise HTTPException(503,"VNPay chưa được cấu hình")
    from ..checkout import require_checkout
    require_checkout(db,booking)
    vnp_TmnCode = settings.tmn_code
    vnp_HashSecret = settings.hash_secret
    vnp_Url = settings.vnpay_url

    # Đồng bộ với thời gian giữ ghế/booking pending 10 phút.
    now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    create_date = now.strftime('%Y%m%d%H%M%S')
    deadline = booking.expires_at
    if deadline is not None:
        if deadline.tzinfo is None:
            deadline = deadline.replace(tzinfo=ZoneInfo("UTC"))
        deadline = deadline.astimezone(ZoneInfo("Asia/Ho_Chi_Minh"))
        if deadline <= now:
            raise HTTPException(409, "Đơn hàng đã hết hạn thanh toán")
    expire_date = min(deadline or now + timedelta(minutes=10), now + timedelta(minutes=10)).strftime('%Y%m%d%H%M%S')

    # VNPay yêu cầu amount là số nguyên (nhân 100 để đổi từ VND sang xu/đồng nhỏ nhất)
    vnp_amount = int(Decimal(str(booking.total_amount)) * 100)
    if vnp_amount <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Số tiền booking không hợp lệ"
        )

    # Lấy IP client
    client_ip = "127.0.0.1"
    if http_request.client and http_request.client.host:
        client_ip = http_request.client.host
    forwarded = http_request.headers.get("x-forwarded-for")
    if forwarded:
        client_ip = forwarded.split(",")[0].strip()

    attempt = PaymentRepository.create_attempt(db, booking)
    create_date = attempt.created_at.astimezone(ZoneInfo('Asia/Ho_Chi_Minh')).strftime('%Y%m%d%H%M%S')
    expire_date = min(deadline or attempt.created_at.astimezone(ZoneInfo('Asia/Ho_Chi_Minh')) + timedelta(minutes=10), attempt.created_at.astimezone(ZoneInfo('Asia/Ho_Chi_Minh')) + timedelta(minutes=10)).strftime('%Y%m%d%H%M%S')
    vnp_Params = {
        'vnp_Version': '2.1.0',
        'vnp_Command': 'pay',
        'vnp_TmnCode': vnp_TmnCode,
        'vnp_Amount': str(vnp_amount),
        'vnp_CurrCode': 'VND',
        'vnp_TxnRef': attempt.merchant_ref,
        'vnp_OrderInfo': f"Thanh toan ve phim booking {booking.id}",
        'vnp_OrderType': 'other',
        'vnp_Locale': 'vn',
        'vnp_ReturnUrl': f"{settings.frontend_url.rstrip('/')}/payment-result",
        'vnp_CreateDate': create_date,
        'vnp_ExpireDate': expire_date,
        'vnp_IpAddr': client_ip
    }

    # Sắp xếp params theo alphabet
    sorted_params = sorted(vnp_Params.items())

    # Tạo hash data - URL encode giá trị theo chuẩn VNPay
    hash_data = '&'.join([f"{k}={urllib.parse.quote_plus(str(v))}" for k, v in sorted_params])

    # Tạo secure hash HMAC-SHA512
    secure_hash = hmac.new(
        vnp_HashSecret.encode('utf-8'),
        hash_data.encode('utf-8'),
        hashlib.sha512
    ).hexdigest()

    # URL chuyển hướng tới VNPay Sandbox
    payment_url = f"{vnp_Url}?{hash_data}&vnp_SecureHash={secure_hash}"
    db.commit()
    logger.info(f"Generated VNPay URL for booking {request.bookingId}")

    return VNPayURLResponse(paymentUrl=payment_url)


@router.post("/vnpay-return", response_model=PaymentConfirmResponse)
def vnpay_return_post(
    payment_data: VNPayReturnRequest,
    db: Session = Depends(get_session)
):
    """
    Xác nhận giao dịch VNPay qua Return URL (POST từ Frontend)
    """
    params = payment_data.model_dump(by_alias=True, exclude_none=True)
    if not verify_vnpay_signature(params):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Chữ ký VNPay không hợp lệ"
        )

    booking_ref = payment_data.vnp_TxnRef or payment_data.bookingId
    try:
        booking_id = PaymentService.resolve_booking_id(db, booking_ref)
    except (HTTPException, TypeError, ValueError):
        return PaymentConfirmResponse(
            status="failed",
            booking=None,
            message="Booking ID không hợp lệ"
        )

    result = PaymentService.confirm_vnpay_payment(
        db=db,
        booking_id=booking_id,
        vnp_response_code=payment_data.vnp_ResponseCode,
        vnp_params=params
    )

    return PaymentConfirmResponse(**result)


@router.get("/vnpay-return", response_model=PaymentConfirmResponse)
def vnpay_return_get(
    http_request: Request,
    db: Session = Depends(get_session)
):
    """
    Xác nhận giao dịch VNPay qua Return URL (GET trực tiếp)
    """
    params = dict(http_request.query_params)
    if not verify_vnpay_signature(params):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Chữ ký VNPay không hợp lệ"
        )

    booking_ref = params.get("vnp_TxnRef")
    try:
        booking_id = PaymentService.resolve_booking_id(db, booking_ref)
    except (HTTPException, TypeError, ValueError):
        return PaymentConfirmResponse(
            status="failed",
            booking=None,
            message="Booking ID không hợp lệ"
        )

    response_code = params.get("vnp_ResponseCode", "")
    result = PaymentService.confirm_vnpay_payment(
        db=db,
        booking_id=booking_id,
        vnp_response_code=response_code,
        vnp_params=params
    )

    return PaymentConfirmResponse(**result)


@router.get("/vnpay-ipn", response_model=VNPayIPNResponse)
def vnpay_ipn_get(
    http_request: Request,
    db: Session = Depends(get_session)
):
    """
    Webhook tiếp nhận Instant Payment Notification (IPN) từ VNPay Server (GET)
    """
    params = dict(http_request.query_params)
    result = PaymentService.process_vnpay_ipn(db=db, params=params)
    return VNPayIPNResponse(**result)


@router.post("/vnpay-ipn", response_model=VNPayIPNResponse)
async def vnpay_ipn_post(
    http_request: Request,
    db: Session = Depends(get_session)
):
    """
    Webhook tiếp nhận Instant Payment Notification (IPN) từ VNPay Server (POST)
    """
    params = dict(http_request.query_params)
    try:
        if "application/json" in http_request.headers.get("content-type", ""):
            body_params = await http_request.json()
            if isinstance(body_params, dict):
                params.update(body_params)
        else:
            form_params = await http_request.form()
            params.update(dict(form_params))
    except Exception as exc:
        logger.warning(f"Could not parse VNPay IPN POST body: {exc}")
    result = PaymentService.process_vnpay_ipn(db=db, params=params)
    return VNPayIPNResponse(**result)


@router.get("/status/{booking_id}")
def get_payment_status(
    booking_id: int,
    db: Session = Depends(get_session),
    current_user: User = Depends(get_current_user)
):
    """
    Tra cứu trạng thái thanh toán của booking
    """
    return PaymentService.get_payment_status(
        db=db,
        booking_id=booking_id,
        user_id=current_user.id
    )
