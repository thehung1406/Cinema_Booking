from sqlalchemy import select, text
from cinema_platform.events import fingerprint
from cinema_platform.consume import RetryableEventError, once
from cinema_platform.reporting import Checkpoint, Fact, Heartbeat, digest_facts
from .models import Projection, SourceState, now
from .config import SOURCES


def source_state(db, source, generation, *, create=True):
    if source not in SOURCES:
        raise ValueError("Unknown source")
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:source,18))"),
        {"source": source},
    )
    row = db.get(SourceState, source)
    if row and row.generation != str(generation):
        raise ValueError(
            "Source generation changed; freeze and reconcile restore first"
        )
    if row is None and create:
        row = SourceState(source=source, generation=str(generation))
        db.add(row)
        db.flush()
    return row


def apply(db, value):
    fact = Fact.model_validate(value)
    state = source_state(db, fact.source, fact.generation)
    key = (fact.source, fact.kind, fact.key)
    old = db.get(Projection, key)
    payload = fact.model_dump(mode="json")
    sha = fingerprint(payload)
    if old and old.version > fact.version:
        return "old"
    if old and old.version == fact.version:
        if old.sha256 != sha:
            raise ValueError("Conflicting entity version")
        return "duplicate"
    if not old:
        old = Projection(source=fact.source, kind=fact.kind, key=fact.key)
        db.add(old)
    old.version = fact.version
    old.deleted = fact.deleted
    old.fact = payload
    old.sha256 = sha
    old.received_at = now()
    # A replacement may be ahead of another key from the same owner transaction.
    state.invalidate_verification()
    state.observed_at = now()
    db.flush()
    return "applied"


def source_digest(db, source):
    rows = list(
        db.scalars(
            select(Projection)
            .where(Projection.source == source)
            .order_by(Projection.kind, Projection.key)
        )
    )
    return len(rows), digest_facts([row.fact for row in rows])


def _record_signal(db, event, data, *, heartbeat):
    state = source_state(db, data.source, data.generation, create=not heartbeat)
    if state is None or event.aggregate_version < state.checkpoint_version:
        return

    advertised = (data.count, data.sha256)
    if event.aggregate_version == state.checkpoint_version:
        if state.checkpoint_sha256 is not None and advertised != (
            state.checkpoint_count,
            state.checkpoint_sha256,
        ):
            raise ValueError("Conflicting report digest for checkpoint version")
        if not heartbeat or (state.checkpoint_at and data.as_of <= state.checkpoint_at):
            return

    if state.projection_count is None or state.projection_sha256 is None:
        state.projection_count, state.projection_sha256 = source_digest(db, data.source)
    state.checkpoint_version = event.aggregate_version
    state.checkpoint_at = data.as_of
    state.checkpoint_count, state.checkpoint_sha256 = advertised
    state.verified_at = (
        data.as_of
        if (state.projection_count, state.projection_sha256) == advertised
        else None
    )
    state.observed_at = now()


def receive(db, event):
    if event.event_type == "ReportFactChanged.v1":
        fact = Fact.model_validate(event.data)
        if (
            event.producer != "reporting-source:" + fact.source
            or event.aggregate_id != f"{fact.source}:{fact.kind}:{fact.key}"
            or event.aggregate_version != fact.version
        ):
            raise ValueError("Invalid report aggregate")
        return once(db, "reporting.facts.v1", event, lambda: apply(db, fact))
    if event.event_type in {"ReportCheckpoint.v1", "ReportHeartbeat.v1"}:
        heartbeat = event.event_type == "ReportHeartbeat.v1"
        data = (Heartbeat if heartbeat else Checkpoint).model_validate(event.data)
        kind = "heartbeat" if heartbeat else "checkpoint"
        if (
            event.producer != f"reporting-source:{data.source}"
            or event.aggregate_id != f"{data.source}:{kind}"
        ):
            raise ValueError(f"Invalid report {kind}")
        if heartbeat:
            return _record_signal(db, event, data, heartbeat=True)
        return once(
            db,
            "reporting.facts.v1",
            event,
            lambda: _record_signal(db, event, data, heartbeat=False),
        )
    if event.event_type not in {
        "BookingConfirmed.v1",
        "CheckoutCreated.v1",
        "BookingExpired.v1",
        "PaymentCaptured.v1",
        "PaymentBookingResult.v1",
        "ReviewChanged.v1",
        "ReviewSentimentUpdated.v1",
    }:
        raise ValueError("Unsupported reporting event")
    from .reports import readiness

    if not readiness(db):
        raise RetryableEventError(
            "Bootstrap must cover legacy business events before ACK"
        )
