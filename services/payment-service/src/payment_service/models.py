from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import Integer, String, Numeric, DateTime, JSON, Index, UniqueConstraint, CheckConstraint, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def now():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("provider", "transaction_ref", name="uq_payment_provider_transaction"),
        Index(
            "uq_payment_pending_checkout",
            "booking_id",
            "checkout_version",
            unique=True,
            postgresql_where=text("status = 'PENDING'"),
        ),
        CheckConstraint("amount>0", name="ck_payment_amount_positive"),
        CheckConstraint("status IN ('PENDING','PAID','FAILED','CANCELLED')", name="ck_payment_status"),
        CheckConstraint(
            "fulfillment_outcome IS NULL OR fulfillment_outcome IN ('PENDING','CONFIRMED','REJECTED')",
            name="ck_payment_fulfillment_outcome",
        ),
        CheckConstraint(
            "reconciliation_status IS NULL OR reconciliation_status IN ('OPEN','RESOLVED')",
            name="ck_payment_reconciliation_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    booking_id: Mapped[int] = mapped_column(Integer, index=True)
    provider: Mapped[str] = mapped_column(String(30))
    payment_method: Mapped[str] = mapped_column(String(50))
    merchant_ref: Mapped[str] = mapped_column(String(100), unique=True)
    transaction_ref: Mapped[str | None] = mapped_column(String(100))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(3), default="VND")
    status: Mapped[str] = mapped_column(String(20), default="PENDING")
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    checkout_version: Mapped[int] = mapped_column(Integer, default=1)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    checkout_digest: Mapped[str] = mapped_column(String(64))
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    booking_date: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    fulfillment_outcome: Mapped[str | None] = mapped_column(String(20), default=None)
    fulfillment_reason: Mapped[str | None] = mapped_column(String(100), default=None)
    fulfillment_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    reconciliation_status: Mapped[str | None] = mapped_column(String(20), default=None, index=True)
    reconciliation_reason: Mapped[str | None] = mapped_column(String(100), default=None)
    reconciliation_detail: Mapped[dict | None] = mapped_column(JSON, default=None)
    reconciliation_opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
