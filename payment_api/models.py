from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Money:
    amount_minor: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))


class Payment(Money, Base):
    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint(
            "amount_minor BETWEEN 1 AND 999999999999", name="ck_payment_amount"
        ),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_payment_currency"),
        CheckConstraint(
            "refunded_minor BETWEEN 0 AND amount_minor AND (captured OR refunded_minor = 0)",
            name="ck_payment_refund_balance",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    captured: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    refunded_minor: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))

    @property
    def status(self):
        if not self.captured:
            return "pending"
        if self.refunded_minor == self.amount_minor:
            return "refunded"
        if self.refunded_minor:
            return "partially_refunded"
        return "captured"


class CaptureEvent(Money, Base):
    __tablename__ = "capture_events"
    __table_args__ = (
        CheckConstraint(
            "amount_minor BETWEEN 1 AND 999999999999", name="ck_event_amount"
        ),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_event_currency"),
        CheckConstraint(
            "(status IN ('pending', 'applied') AND reason IS NULL) OR "
            "(status = 'rejected' AND reason IS NOT NULL AND "
            "reason IN ('capture_mismatch', 'already_captured'))",
            name="ck_event_status_reason",
        ),
        Index(
            "ix_events_pending_payment",
            "payment_id",
            "received_at",
            "event_id",
            postgresql_where=text("status = 'pending'"),
        ),
    )

    event_id: Mapped[UUID] = mapped_column(primary_key=True)
    # The payment may arrive after its event, so the inbox can record an absent payment ID.
    payment_id: Mapped[UUID]
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.clock_timestamp(),
    )
    status: Mapped[str] = mapped_column(String(8), server_default=text("'pending'"))
    reason: Mapped[str | None] = mapped_column(String(24))


class Capture(Money, Base):
    __tablename__ = "captures"
    __table_args__ = (
        CheckConstraint(
            "amount_minor BETWEEN 1 AND 999999999999", name="ck_capture_amount"
        ),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_capture_currency"),
    )

    payment_id: Mapped[UUID] = mapped_column(
        ForeignKey("payments.id"), primary_key=True
    )
    event_id: Mapped[UUID] = mapped_column(
        ForeignKey("capture_events.event_id"), unique=True
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.clock_timestamp(),
    )


class Refund(Money, Base):
    __tablename__ = "refunds"
    __table_args__ = (
        CheckConstraint(
            "amount_minor BETWEEN 1 AND 999999999999", name="ck_refund_amount"
        ),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="ck_refund_currency"),
        UniqueConstraint("payment_id", "idempotency_key", name="uq_refund_payment_key"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True)
    payment_id: Mapped[UUID] = mapped_column(ForeignKey("payments.id"))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.clock_timestamp(),
    )
