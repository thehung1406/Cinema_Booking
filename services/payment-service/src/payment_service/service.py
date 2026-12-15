from copy import deepcopy
from decimal import Decimal, InvalidOperation
from uuid import NAMESPACE_URL, uuid4, uuid5
from fastapi import HTTPException
from sqlalchemy import case, select, text
from sqlalchemy.exc import IntegrityError
from cinema_platform.consume import once
from cinema_platform.dberrors import violated_constraint
from cinema_platform.events import EventEnvelope, OutboxRecord
from cinema_platform.outbox import enqueue
from cinema_platform.payment_contracts import BookingResult, Captured
from .config import settings
from .models import Payment, now

TRANSIENT_REASONS = {"PAID_UNCONFIRMED", "EVENT_BLOCKED"}
_REASON_PRIORITY = {
    "AMOUNT_MISMATCH": 1,
    "DUPLICATE_PAYMENT": 2,
    "ADDITIONAL_COLLECTION": 3,
    "PROVIDER_REFERENCE_CONFLICT": 4,
    "LEGACY_RECONCILIATION_REQUIRED": 5,
    "BOOKING_REJECTED": 6,
    "EVENT_BLOCKED": 7,
    "PAID_UNCONFIRMED": 8,
}


def lock_booking_payments(db, booking_id):
    db.execute(text("SET LOCAL lock_timeout = '5s'"))
    return list(
        db.scalars(
            select(Payment)
            .where(Payment.booking_id == booking_id)
            .order_by(Payment.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )


def _reason_rank(reason):
    return _REASON_PRIORITY.get(reason, 99)


def open_case(db, payment_id, reason, reference="", detail=None):
    payment = db.get(Payment, payment_id)
    if payment is None:
        raise ValueError("Unknown payment")
    prev_status, prev_reason = payment.reconciliation_status, payment.reconciliation_reason
    prev_detail = deepcopy(payment.reconciliation_detail or {})
    merged = deepcopy(prev_detail)
    if detail:
        merged.update(detail)
    cur = payment.reconciliation_reason if payment.reconciliation_status == "OPEN" else None
    if reference and ("reference" not in merged or _reason_rank(reason) <= _reason_rank(cur or reason)):
        merged["reference"] = reference
    if cur is not None:
        if cur != reason:
            other = list(merged.get("other_reasons") or [])
            if _reason_rank(reason) < _reason_rank(cur):
                if cur not in other:
                    other.append(cur)
                payment.reconciliation_reason = reason
            elif reason not in other:
                other.append(reason)
            merged["other_reasons"] = sorted(
                {r for r in other if r != payment.reconciliation_reason},
                key=_reason_rank,
            )
    else:
        payment.reconciliation_status = "OPEN"
        payment.reconciliation_reason = reason
        merged.pop("other_reasons", None)
    if (payment.reconciliation_status, payment.reconciliation_reason, merged) != (
        prev_status,
        prev_reason,
        prev_detail,
    ):
        stamp = now()
        if prev_status != "OPEN":
            payment.reconciliation_opened_at = stamp
        payment.reconciliation_detail = merged
        payment.updated_at = stamp
    return payment


def attempt(db, fact, user_id):
    if fact.user_id != user_id:
        raise HTTPException(403, "Bạn không có quyền thanh toán đơn này")
    lock_booking_payments(db, fact.booking_id)
    existing = db.scalar(
        select(Payment)
        .where(Payment.booking_id == fact.booking_id, Payment.checkout_version == fact.booking_version)
        .order_by(Payment.id)
    )
    if existing and any(
        getattr(existing, col) != val
        for col, val in (
            ("user_id", fact.user_id),
            ("amount", fact.amount),
            ("currency", fact.currency),
            ("deadline", fact.deadline),
            ("checkout_digest", fact.digest),
            ("payment_method", fact.payment_method),
            ("booking_date", fact.booking_date),
        )
    ):
        raise ValueError("Immutable checkout changed")
    if (
        fact.booking_status != "PENDING"
        or fact.payment_status not in {"PENDING", "FAILED"}
        or fact.deadline <= now()
    ):
        raise HTTPException(409, "Checkout đã hết hạn hoặc không còn chờ thanh toán")
    if db.scalar(select(Payment.id).where(Payment.booking_id == fact.booking_id, Payment.status == "PAID")):
        raise HTTPException(409, "Đã thu tiền; đang xác nhận vé hoặc cần đối soát")
    payment = db.scalar(
        select(Payment)
        .where(
            Payment.booking_id == fact.booking_id,
            Payment.checkout_version == fact.booking_version,
            Payment.status == "PENDING",
        )
        .order_by(Payment.id)
    )
    if payment is None:
        payment = Payment(
            booking_id=fact.booking_id,
            checkout_version=fact.booking_version,
            user_id=fact.user_id,
            checkout_digest=fact.digest,
            deadline=fact.deadline,
            booking_date=fact.booking_date,
            provider="VNPAY",
            payment_method=fact.payment_method,
            merchant_ref=uuid4().hex,
            amount=fact.amount,
            currency=fact.currency,
        )
        try:
            db.add(payment)
            db.flush()
        except IntegrityError as exc:
            if violated_constraint(exc) != "uq_payment_pending_checkout":
                raise
            db.rollback()
            existing_pending = db.scalar(
                select(Payment)
                .where(
                    Payment.booking_id == fact.booking_id,
                    Payment.checkout_version == fact.booking_version,
                    Payment.status == "PENDING",
                )
                .order_by(Payment.id)
            )
            if existing_pending is not None:
                return existing_pending
            raise HTTPException(409, "Giao dịch đang được xử lý; vui lòng thử lại") from exc
    db.commit()
    return payment


def capture_event(db, payment, amount):
    data = Captured(
        payment_id=payment.id,
        booking_id=payment.booking_id,
        booking_version=payment.checkout_version,
        checkout_digest=payment.checkout_digest,
        amount=amount,
        currency=payment.currency,
        transaction_ref=payment.transaction_ref,
        collected_at=payment.paid_at,
    )
    event = EventEnvelope(
        event_id=uuid5(NAMESPACE_URL, f"payment:{payment.id}:PaymentCaptured.v1"),
        event_type="PaymentCaptured.v1",
        producer="payment",
        aggregate_id=f"payment:{payment.id}",
        aggregate_version=1,
        correlation_id=f"booking:{payment.booking_id}",
        data=data.model_dump(mode="json"),
    )
    if db.get(OutboxRecord, str(event.event_id)) is None:
        enqueue(db, event, "public")


def record(db, params):
    payment = db.scalar(select(Payment).where(Payment.merchant_ref == params.get("vnp_TxnRef")))
    if payment is None:
        raise HTTPException(404, "Giao dịch không tồn tại")
    lock_booking_payments(db, payment.booking_id)
    if params.get("vnp_TmnCode") != settings.tmn_code:
        raise HTTPException(400, "Merchant không khớp")
    try:
        raw = str(params["vnp_Amount"])
        if not raw.isascii() or not raw.isdigit() or len(raw) > 14:
            raise ValueError()
        amount = (Decimal(int(raw)) / 100).quantize(Decimal("0.01"))
        if amount <= 0:
            raise ValueError()
    except (KeyError, ValueError, InvalidOperation):
        raise HTTPException(400, "Số tiền provider không hợp lệ")
    success = (
        params.get("vnp_ResponseCode") == "00"
        and params.get("vnp_TransactionStatus", params.get("vnp_ResponseCode")) == "00"
    )
    txn = str(params.get("vnp_TransactionNo") or "0")
    if len(txn) > 100 or (success and txn == "0"):
        raise HTTPException(400, "Thiếu tham chiếu provider")

    mismatch = amount != payment.amount
    if success:
        if payment.status == "PAID":
            detail = payment.reconciliation_detail or {}
            primary_amount = Decimal(str(detail["collected"])) if "collected" in detail else payment.amount
            if payment.transaction_ref == txn and amount == primary_amount:
                return payment, True, mismatch
            conflict_ref = detail.get("conflict_reference") or detail.get("reference")
            if (
                payment.transaction_ref is None
                and payment.fulfillment_reason == "PROVIDER_REFERENCE_CONFLICT"
                and conflict_ref == txn
                and amount == primary_amount
            ):
                return payment, True, mismatch
            extras = list(detail.get("extra_collections") or [])
            if any(e.get("txn") == txn and Decimal(str(e.get("amount"))) == amount for e in extras):
                return payment, True, mismatch
            entry = {"txn": txn, "amount": str(amount)}
            open_case(
                db,
                payment.id,
                "ADDITIONAL_COLLECTION",
                txn,
                {"amount": str(amount), "extra_collections": [*extras, entry]},
            )
            db.flush()
            return payment, False, mismatch

        stamp = now()
        other = db.scalar(
            select(Payment).where(
                Payment.provider == "VNPAY",
                Payment.transaction_ref == txn,
                Payment.id != payment.id,
            )
        )
        if other:
            # Preserve this receipt and PAID outcome without breaking the unique
            # provider transaction reference on the primary financial ledger.
            payment.status = "PAID"
            payment.paid_at = stamp
            payment.fulfillment_outcome = "REJECTED"
            payment.fulfillment_reason = "PROVIDER_REFERENCE_CONFLICT"
            payment.fulfillment_updated_at = stamp
            conflict_detail = {"conflict_reference": txn}
            if mismatch:
                conflict_detail.update(expected=str(payment.amount), collected=str(amount))
            open_case(db, payment.id, "PROVIDER_REFERENCE_CONFLICT", txn, conflict_detail)
        else:
            existing_paid = db.scalar(
                select(Payment.id)
                .where(
                    Payment.booking_id == payment.booking_id,
                    Payment.status == "PAID",
                    Payment.transaction_ref.is_not(None),
                    Payment.id != payment.id,
                )
                .order_by(
                    case((Payment.fulfillment_outcome == "CONFIRMED", 0), else_=1),
                    Payment.paid_at.asc(),
                    Payment.id.asc(),
                )
            )
            payment.status = "PAID"
            payment.transaction_ref = txn
            payment.paid_at = stamp
            payment.fulfillment_outcome = "PENDING"
            payment.fulfillment_reason = "AWAITING_BOOKING"
            payment.fulfillment_updated_at = stamp
            if mismatch:
                open_case(
                    db,
                    payment.id,
                    "AMOUNT_MISMATCH",
                    txn,
                    {"expected": str(payment.amount), "collected": str(amount)},
                )
            if existing_paid is not None:
                open_case(db, payment.id, "DUPLICATE_PAYMENT", str(existing_paid))
            capture_event(db, payment, amount)
        payment.updated_at = stamp
        db.flush()
        return payment, False, mismatch

    if payment.status in {"PAID", "FAILED", "CANCELLED"}:
        return payment, True, mismatch
    payment.status = "FAILED"
    payment.updated_at = now()
    db.flush()
    return payment, False, mismatch


def receive_result(db, event):
    if event.event_type != "PaymentBookingResult.v1" or event.producer != "booking" or event.aggregate_version != 1:
        raise ValueError("Unsupported Booking result")
    result = BookingResult.model_validate(event.data)
    if event.aggregate_id != f"payment:{result.payment_id}":
        raise ValueError("Wrong result aggregate")

    def apply():
        payment = db.get(Payment, result.payment_id)
        if payment is None:
            raise ValueError("Unknown payment result")
        lock_booking_payments(db, payment.booking_id)
        if (
            payment.status != "PAID"
            or result.booking_id != payment.booking_id
            or result.booking_version != payment.checkout_version
            or result.checkout_digest != payment.checkout_digest
        ):
            raise ValueError("Result checkout mismatch")
        if payment.fulfillment_outcome in {"CONFIRMED", "REJECTED"} and (
            payment.fulfillment_outcome,
            payment.fulfillment_reason,
        ) != (result.outcome, result.reason):
            raise ValueError("Conflicting Booking outcome")
        stamp = now()
        payment.fulfillment_outcome = result.outcome
        payment.fulfillment_reason = result.reason
        payment.fulfillment_updated_at = stamp
        payment.updated_at = stamp
        if payment.reconciliation_status == "OPEN":
            merged = dict(payment.reconciliation_detail or {})
            candidates = [payment.reconciliation_reason, *(merged.get("other_reasons") or [])]
            remaining = sorted(
                {r for r in candidates if r and r not in TRANSIENT_REASONS},
                key=_reason_rank,
            )
            if remaining:
                payment.reconciliation_reason = remaining[0]
                if len(remaining) > 1:
                    merged["other_reasons"] = remaining[1:]
                else:
                    merged.pop("other_reasons", None)
            else:
                merged.pop("other_reasons", None)
                payment.reconciliation_status = "RESOLVED"
            payment.reconciliation_detail = merged
        if result.outcome == "REJECTED":
            open_case(db, payment.id, "BOOKING_REJECTED", result.reason)

    return once(db, "payment.booking.v1", event, apply)


def view(db, booking_id, user_id=None):
    payments = list(db.scalars(select(Payment).where(Payment.booking_id == booking_id).order_by(Payment.id)))
    if not payments:
        return None
    latest = max(payments, key=lambda p: (p.checkout_version, p.id))
    if user_id is not None and latest.user_id != user_id:
        raise HTTPException(403, "Bạn không có quyền xem giao dịch")
    paid = [p for p in payments if p.status == "PAID"]
    confirmed = any(p.fulfillment_outcome == "CONFIRMED" for p in paid)
    review = any(p.reconciliation_status == "OPEN" for p in paid)
    rejected = any(p.fulfillment_outcome == "REJECTED" for p in paid)
    stage = (
        "ISSUED"
        if confirmed
        else "REQUIRES_REVIEW"
        if review or rejected
        else "PROCESSING"
        if paid
        else "FAILED"
        if all(p.status in {"FAILED", "CANCELLED"} for p in payments)
        else "AWAITING_PAYMENT"
    )
    provider = "PAID" if paid else "FAILED" if stage == "FAILED" else "PENDING"
    return dict(
        booking_id=booking_id,
        payment_status=provider,
        provider_status=provider,
        fulfillment_status=stage,
        requires_review=review or rejected,
        total_amount=str(latest.amount),
        currency=latest.currency,
        booking_date=latest.booking_date,
        payment_method=latest.payment_method,
        booking_status="CONFIRMED" if confirmed else None,
        can_retry=not paid and latest.deadline > now(),
    )


def view_from_fact(fact):
    return dict(
        booking_id=fact.booking_id,
        payment_status="PENDING",
        provider_status="PENDING",
        fulfillment_status="AWAITING_PAYMENT",
        requires_review=False,
        total_amount=str(fact.amount),
        currency=fact.currency,
        booking_date=fact.booking_date,
        payment_method=fact.payment_method,
        booking_status=None,
        can_retry=fact.booking_status == "PENDING" and fact.deadline > now(),
    )
