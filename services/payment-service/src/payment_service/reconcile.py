"""Recover lost acknowledgements without manufacturing provider success or refunds."""
from datetime import timedelta
from uuid import NAMESPACE_URL, uuid5
from fastapi import HTTPException
from sqlalchemy import func, or_, select
from sqlmodel import Session
from cinema_platform.events import EventEnvelope, OutboxRecord
from cinema_platform.payment_contracts import BookingResult
from . import clients, service
from .models import Payment, now

AUTO_CAPTURE_RETRY_DELAYS = (30, 60, 120)


def retry_capture(db, payment_id, *, published_before=None):
    """Reset a capture after checking the current row under its lock."""
    event_id = str(uuid5(NAMESPACE_URL, f"payment:{payment_id}:PaymentCaptured.v1"))
    row = db.get(OutboxRecord, event_id, with_for_update=True, populate_existing=True)
    if row is None or row.status == "PUBLISHING":
        return False
    if published_before is not None and (
        row.status != "PUBLISHED" or row.published_at is None or row.published_at > published_before
    ):
        return False
    row.status, row.attempts, row.available_at, row.last_error = "PENDING", 0, now(), None
    row.lease_token = row.lease_until = None
    return True


def tick(engine):
    with Session(engine) as db:
        ids = list(
            db.scalars(
                select(Payment.id).where(
                    Payment.status == "PAID",
                    or_(Payment.fulfillment_outcome.is_(None), Payment.fulfillment_outcome == "PENDING"),
                )
            )
        )
    for payment_id in ids:
        result = None
        try:
            result = BookingResult.model_validate(clients.booking_call(f"/internal/v1/payment-results/{payment_id}"))
        except (HTTPException, ValueError):
            pass
        with Session(engine) as db, db.begin():
            payment = db.get(Payment, payment_id)
            if result:
                # The recovery envelope is stable across polling and has a distinct
                # identity from the broker envelope. A conflicting outcome is rejected.
                event = EventEnvelope(
                    event_id=uuid5(NAMESPACE_URL, f"payment-result-poll:{payment_id}"),
                    occurred_at=payment.paid_at,
                    event_type="PaymentBookingResult.v1",
                    producer="booking",
                    aggregate_id=f"payment:{payment_id}",
                    aggregate_version=1,
                    correlation_id=f"booking:{payment.booking_id}",
                    data=result.model_dump(mode="json"),
                )
                service.receive_result(db, event)
            service.lock(db, payment.booking_id)
            db.refresh(payment)
            if payment.fulfillment_outcome in {"CONFIRMED", "REJECTED"}:
                continue
            outbox = db.get(OutboxRecord, str(uuid5(NAMESPACE_URL, f"payment:{payment_id}:PaymentCaptured.v1")))
            if outbox and outbox.status == "BLOCKED":
                service.open_case(db, payment_id, "EVENT_BLOCKED")
            checked_at = now()
            if not payment.paid_at or payment.paid_at > checked_at - timedelta(seconds=30):
                continue
            payment = service.open_case(db, payment_id, "PAID_UNCONFIRMED")
            if outbox is None or outbox.status != "PUBLISHED":
                continue

            detail = dict(payment.reconciliation_detail or {})
            retries = detail.get("auto_capture_retries", 0)
            if retries >= len(AUTO_CAPTURE_RETRY_DELAYS):
                continue
            retry_before = checked_at - timedelta(seconds=AUTO_CAPTURE_RETRY_DELAYS[retries])
            if retry_capture(db, payment_id, published_before=retry_before):
                payment.reconciliation_detail = {**detail, "auto_capture_retries": retries + 1}
                payment.updated_at = checked_at
    with Session(engine) as db:
        return db.scalar(select(func.count()).select_from(Payment).where(Payment.reconciliation_status == "OPEN"))
