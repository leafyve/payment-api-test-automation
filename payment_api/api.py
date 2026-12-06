import logging
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from payment_api.db import engine_from_env
from payment_api.models import Capture, CaptureEvent, Payment, Refund

logger = logging.getLogger(__name__)

MinorAmount = Annotated[int, Field(strict=True, ge=1, le=999_999_999_999)]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$", min_length=3, max_length=3)]
IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9._:-]+$",
    ),
]

ERRORS = {
    "payment_exists": "A payment with this ID already exists.",
    "payment_not_found": "The payment does not exist.",
    "payment_not_captured": "Only a captured payment can be refunded.",
    "event_payload_conflict": "This event ID was received with a different payload.",
    "capture_mismatch": "Capture amount and currency must match the payment.",
    "already_captured": "The payment has already been captured.",
    "idempotency_conflict": "This payment and idempotency key already have a different refund amount.",
    "refund_limit_exceeded": "The amount exceeds the remaining refundable balance.",
    "internal_error": "The request failed.",
}


class MoneyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_minor: MinorAmount
    currency: Currency


class PaymentInput(MoneyInput):
    payment_id: UUID


class CaptureInput(PaymentInput):
    event_id: UUID


class RefundInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount_minor: MinorAmount


class PaymentView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    payment_id: UUID = Field(validation_alias="id")
    status: Literal["pending", "captured", "partially_refunded", "refunded"]
    amount_minor: int
    refunded_minor: int
    currency: str


class EventView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    event_id: UUID
    payment_id: UUID
    status: Literal["pending", "applied", "rejected"]
    reason: str | None


class RefundView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    refund_id: UUID = Field(validation_alias="id")
    payment_id: UUID
    amount_minor: int
    currency: str
    occurred_at: datetime


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    detail: ErrorDetail


CONFLICT = {"model": ErrorResponse, "description": "State, amount or identity conflict"}
NOT_FOUND = {"model": ErrorResponse, "description": "Payment not found"}


def error(status_code, code):
    return HTTPException(status_code, detail={"code": code, "message": ERRORS[code]})


def lock_payment_identity(session: Session, payment_id: UUID):
    # A payment row might not exist. Both entry points take the same transaction lock.
    key = int.from_bytes(payment_id.bytes[:8], byteorder="big", signed=True)
    session.execute(select(func.pg_advisory_xact_lock(key)))


def apply_capture(session: Session, payment: Payment, event: CaptureEvent):
    if (event.amount_minor, event.currency) != (payment.amount_minor, payment.currency):
        event.status, event.reason = "rejected", "capture_mismatch"
    elif payment.captured:
        event.status, event.reason = "rejected", "already_captured"
    else:
        payment.captured = True
        event.status = "applied"
        session.add(
            Capture(
                payment_id=payment.id,
                event_id=event.event_id,
                amount_minor=event.amount_minor,
                currency=event.currency,
            )
        )


def create_app(engine: Engine | None = None) -> FastAPI:
    owns_engine = engine is None
    if engine is None:
        engine = engine_from_env()
    sessions = sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            if owns_engine:
                engine.dispose()

    app = FastAPI(
        title="Payment API Test Automation",
        description="A simulated payment ledger for transaction-focused PostgreSQL integration tests.",
        version="1.0.0",
        lifespan=lifespan,
        responses={
            500: {"model": ErrorResponse, "description": "Unexpected request failure"}
        },
    )

    @app.exception_handler(Exception)
    async def unexpected_error(_request, exc):
        # Log the exception type. SQL parameters and database connection details stay out of responses.
        logger.error("Unexpected payment request failure (%s)", type(exc).__name__)
        failure = error(500, "internal_error")
        return JSONResponse({"detail": failure.detail}, status_code=500)

    @app.post("/payments", status_code=201, responses={409: CONFLICT})
    def create_payment(payload: PaymentInput) -> PaymentView:
        with sessions.begin() as session:
            lock_payment_identity(session, payload.payment_id)
            if session.get(Payment, payload.payment_id) is not None:
                raise error(409, "payment_exists")

            payment = Payment(
                id=payload.payment_id,
                amount_minor=payload.amount_minor,
                currency=payload.currency,
            )
            session.add(payment)
            session.flush()

            pending = session.scalars(
                select(CaptureEvent)
                .where(
                    CaptureEvent.payment_id == payment.id,
                    CaptureEvent.status == "pending",
                )
                .order_by(CaptureEvent.received_at, CaptureEvent.event_id)
            )
            for capture_event in pending:
                apply_capture(session, payment, capture_event)

        return PaymentView.model_validate(payment)

    @app.get("/payments/{payment_id}", responses={404: NOT_FOUND})
    def get_payment(payment_id: UUID) -> PaymentView:
        with sessions() as session:
            payment = session.get(Payment, payment_id)
            if payment is None:
                raise error(404, "payment_not_found")
            return PaymentView.model_validate(payment)

    @app.post(
        "/webhooks/captures",
        responses={
            202: {
                "model": EventView,
                "description": "Persisted until payment creation",
            },
            409: CONFLICT,
        },
    )
    def capture_webhook(payload: CaptureInput, response: Response) -> EventView:
        with sessions.begin() as session:
            lock_payment_identity(session, payload.payment_id)
            session.execute(
                insert(CaptureEvent)
                .values(**payload.model_dump())
                .on_conflict_do_nothing(index_elements=[CaptureEvent.event_id])
            )
            capture_event = session.get_one(CaptureEvent, payload.event_id)
            original = (
                capture_event.payment_id,
                capture_event.amount_minor,
                capture_event.currency,
            )
            if original != (payload.payment_id, payload.amount_minor, payload.currency):
                raise error(409, "event_payload_conflict")

            if capture_event.status == "pending":
                payment = session.get(Payment, payload.payment_id)
                if payment is not None:
                    apply_capture(session, payment, capture_event)

        # A business rejection still commits the inbox event and its reason.
        if capture_event.status == "rejected":
            raise error(409, capture_event.reason)
        if capture_event.status == "pending":
            response.status_code = 202
        return EventView.model_validate(capture_event)

    @app.post(
        "/payments/{payment_id}/refunds",
        status_code=201,
        responses={
            200: {
                "model": RefundView,
                "description": "Existing refund for this key and amount",
            },
            404: NOT_FOUND,
            409: CONFLICT,
        },
    )
    def submit_refund(
        payment_id: UUID,
        payload: RefundInput,
        response: Response,
        idempotency_key: IdempotencyKey,
    ) -> RefundView:
        with sessions.begin() as session:
            payment = session.scalar(
                select(Payment).where(Payment.id == payment_id).with_for_update()
            )
            if payment is None:
                raise error(404, "payment_not_found")

            existing = session.scalar(
                select(Refund).where(
                    Refund.payment_id == payment_id,
                    Refund.idempotency_key == idempotency_key,
                )
            )
            if existing is not None:
                if existing.amount_minor != payload.amount_minor:
                    raise error(409, "idempotency_conflict")
                response.status_code = 200
                return RefundView.model_validate(existing)

            if not payment.captured:
                raise error(409, "payment_not_captured")
            if payload.amount_minor > payment.amount_minor - payment.refunded_minor:
                raise error(409, "refund_limit_exceeded")

            payment.refunded_minor += payload.amount_minor
            session.flush()
            refund = Refund(
                id=uuid4(),
                payment_id=payment_id,
                idempotency_key=idempotency_key,
                amount_minor=payload.amount_minor,
                currency=payment.currency,
            )
            session.add(refund)

        return RefundView.model_validate(refund)

    @app.get("/payments/{payment_id}/refunds", responses={404: NOT_FOUND})
    def refund_history(payment_id: UUID) -> list[RefundView]:
        with sessions() as session:
            if session.get(Payment, payment_id) is None:
                raise error(404, "payment_not_found")
            refunds = session.scalars(
                select(Refund)
                .where(Refund.payment_id == payment_id)
                .order_by(Refund.occurred_at, Refund.id)
            )
            return [RefundView.model_validate(refund) for refund in refunds]

    return app
