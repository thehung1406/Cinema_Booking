"""Publish only committed events; publisher confirm precedes local published marker."""

from datetime import timedelta
from uuid import uuid4

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from .events import EventEnvelope, OutboxRecord, ReplayAudit, utcnow

PUBLISH_LEASE = timedelta(seconds=60)


def enqueue(session: Session, event: EventEnvelope, destination: str):
    if destination not in {"public", "notification"}:
        raise ValueError("Unknown integration destination")
    row = OutboxRecord(
        event_id=str(event.event_id), event_type=event.event_type,
        aggregate_id=event.aggregate_id, aggregate_version=event.aggregate_version,
        payload=event.model_dump(mode="json"), destination=destination,
    )
    session.add(row)
    session.flush()
    return row


def relay_one(engine, publish, *, max_attempts=20, event_types=None) -> bool:
    """Claim and finalize in separate transactions around the broker confirm."""
    now = utcnow()
    eligible = or_(
        and_(OutboxRecord.status == "PENDING", OutboxRecord.available_at <= now),
        and_(OutboxRecord.status == "PUBLISHING", OutboxRecord.lease_until <= now),
    )
    statement = (
        select(OutboxRecord)
        .where(eligible)
        .order_by(OutboxRecord.created_at, OutboxRecord.event_id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if event_types:
        statement = statement.where(OutboxRecord.event_type.in_(event_types))

    with Session(engine) as session, session.begin():
        row = session.scalars(statement).one_or_none()
        if row is None:
            return False
        if row.status == "PUBLISHING" and row.attempts >= max_attempts:
            row.status, row.last_error = "BLOCKED", "PublishLeaseExpired"
            row.lease_token = row.lease_until = None
            return True

        row.status = "PUBLISHING"
        row.lease_token = token = str(uuid4())
        row.lease_until = utcnow() + PUBLISH_LEASE
        row.attempts += 1
        event_id, destination, payload, attempts = row.event_id, row.destination, row.payload, row.attempts

    try:
        publish(destination, EventEnvelope.model_validate(payload))
    except Exception as exc:
        # Store only the error class because messages can include credentials or payloads.
        changes = {
            "status": "BLOCKED" if attempts >= max_attempts else "PENDING",
            "available_at": utcnow() + timedelta(seconds=min(2 ** min(attempts, 9), 300)),
            "last_error": type(exc).__name__[:100],
        }
    else:
        changes = {"status": "PUBLISHED", "published_at": utcnow(), "last_error": None}

    with Session(engine) as session, session.begin():
        session.execute(
            update(OutboxRecord)
            .where(
                OutboxRecord.event_id == event_id,
                OutboxRecord.status == "PUBLISHING",
                OutboxRecord.lease_token == token,
            )
            .values(**changes, lease_token=None, lease_until=None)
        )
    return True


def replay(session, event_id: str, actor: str, reason: str):
    if not reason.strip() or len(reason) > 500:
        raise ValueError("An audit reason of 1-500 characters is required")
    row = session.get(OutboxRecord, event_id, with_for_update=True, populate_existing=True)
    if row is None or row.status == "PUBLISHED":
        raise ValueError("Only unpublished events can be retried")
    if row.status == "PUBLISHING":
        raise ValueError("The relay owns this publish attempt until it completes or recovers the lease")
    row.status, row.attempts, row.available_at, row.last_error = "PENDING", 0, utcnow(), None
    row.lease_token = row.lease_until = None
    session.add(ReplayAudit(record_id=event_id, actor=actor, reason=reason))
