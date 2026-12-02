import hashlib
import json
from datetime import timedelta
from fastapi import HTTPException
from cinema_platform.payment_contracts import CheckoutFact


def digest(body):
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":"), default=str).encode()).hexdigest()


def deadline(booking):
    return booking.expires_at or booking.booking_date + timedelta(minutes=10)


def require_checkout(db, booking):
    try:
        return CheckoutFact(booking_id=booking.id, booking_version=booking.booking_version,
            amount=booking.total_amount, currency=booking.currency, deadline=deadline(booking),
            digest=booking.checkout_digest, user_id=booking.user_id,
            payment_method=booking.payment_method, booking_date=booking.booking_date,
            booking_status=booking.booking_status, payment_status=booking.payment_status)
    except ValueError as exc:
        raise HTTPException(409, "Checkout snapshot không khớp đơn") from exc
