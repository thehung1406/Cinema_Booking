"""Caller-owned transaction: inbox insert and business effects commit before ACK."""

import logging
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError, DisconnectionError, OperationalError, TimeoutError
from sqlalchemy.orm import Session

from .broker import connect
from .events import EventEnvelope, InboxRecord, fingerprint

logger = logging.getLogger("cinema.consumer")

# PostgreSQL connection, transaction, lock and availability failures.
_TRANSIENT_SQLSTATES = {"40001", "40P01", "55P03", "53300", "57P01", "57P02", "57P03"}


class RetryableEventError(RuntimeError):
    """The handler cannot process the event yet, but redelivery may succeed."""


def once(db, consumer, event, apply):
    event_id = str(event.event_id)
    checksum = fingerprint(event.model_dump(mode="json"))
    claim = db.execute(
        insert(InboxRecord)
        .values(consumer=consumer, event_id=event_id, payload_sha256=checksum)
        .on_conflict_do_nothing()
        .returning(InboxRecord.event_id)
    ).scalar_one_or_none()
    if claim is None:
        old = db.get(InboxRecord, (consumer, event_id), populate_existing=True)
        if old is None or old.payload_sha256 != checksum:
            raise ValueError("Event ID reused with different payload")
        return False
    apply()
    db.flush()
    return True


def _retryable(exc):
    if isinstance(exc, (RetryableEventError, DisconnectionError, TimeoutError)):
        return True
    if not isinstance(exc, DBAPIError):
        return False
    if exc.connection_invalidated:
        return True
    sqlstate = getattr(exc.orig, "sqlstate", None) or getattr(exc.orig, "pgcode", None)
    if sqlstate:
        return sqlstate.startswith("08") or sqlstate in _TRANSIENT_SQLSTATES
    return isinstance(exc, OperationalError)


def _poison_event_id(event, properties):
    if event is not None:
        return str(event.event_id)
    message_id = getattr(properties, "message_id", None)
    if isinstance(message_id, str):
        try:
            return str(UUID(message_id))
        except ValueError:
            pass
    return "unknown"


def consume_queue(engine, url, queue, receive, *, session_factory=Session):
    connection = connect(url)
    retry_delay = 1

    def callback(channel, method, properties, body):
        nonlocal retry_delay
        event = None
        try:
            if len(body) > 256_000:
                raise ValueError("Oversized event")
            event = EventEnvelope.model_validate_json(body)
            with session_factory(engine) as db, db.begin():
                receive(db, event)
        except ValueError as exc:
            logger.warning(
                "event_rejected queue=%s event_id=%s error_type=%s",
                queue, _poison_event_id(event, properties), type(exc).__name__,
            )
            channel.basic_reject(method.delivery_tag, requeue=False)
        except (RetryableEventError, DBAPIError, DisconnectionError, TimeoutError) as exc:
            if not _retryable(exc):
                raise
            # Both contexts have exited. Service heartbeats while holding this delivery.
            connection.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 5)
            channel.basic_nack(method.delivery_tag, requeue=True)
        else:
            channel.basic_ack(method.delivery_tag)
            retry_delay = 1

    try:
        channel = connection.channel()
        channel.basic_qos(prefetch_count=10)
        channel.basic_consume(queue=queue, on_message_callback=callback, auto_ack=False)
        channel.start_consuming()
    finally:
        if connection.is_open:
            connection.close()
