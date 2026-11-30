from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from cinema_platform.events import EventEnvelope, InboxRecord
from cinema_platform.reporting import Fact, digest_facts
from reporting_service import projection, reports
from reporting_service.bootstrap import bootstrap
from reporting_service.config import Settings, SOURCES
from reporting_service.main import Filters
from reporting_service.models import SourceState

STAMP = datetime(2026, 11, 30, tzinfo=timezone.utc)


def signal(source, generation, version, as_of, facts=(), *, full=False):
    return EventEnvelope(
        event_type="ReportCheckpoint.v1" if full else "ReportHeartbeat.v1",
        producer=f"reporting-source:{source}",
        aggregate_id=f"{source}:{'checkpoint' if full else 'heartbeat'}",
        aggregate_version=version,
        correlation_id="heartbeat-test",
        data=dict(
            source=source,
            generation=str(generation),
            count=len(facts),
            sha256=digest_facts(facts),
            as_of=as_of.isoformat(),
        ),
    )


def test_heartbeat_can_arrive_before_full_and_reruns_neither_digest_nor_inbox(
    reporting_store, monkeypatch
):
    generation = uuid4()
    with Session(reporting_store) as db, db.begin():
        projection.source_state(db, "booking", generation)

    previous = STAMP - timedelta(seconds=10)
    full = signal("booking", generation, 2, previous, full=True)
    first = signal("booking", generation, 2, STAMP)
    with Session(reporting_store) as db, db.begin():
        projection.receive(db, first)

    def unexpected_scan(*_args):
        pytest.fail("An idle heartbeat must reuse the local projection digest")

    monkeypatch.setattr(projection, "source_digest", unexpected_scan)
    later = STAMP + timedelta(seconds=10)
    subsequent = signal("booking", generation, 2, later)
    with Session(reporting_store) as db, db.begin():
        assert projection.receive(db, full)
        projection.receive(db, subsequent)
        observed = db.get(SourceState, "booking").observed_at
        projection.receive(db, first)
        projection.receive(db, subsequent.model_copy(update={"event_id": uuid4()}))
        projection.receive(
            db, signal("booking", generation, 1, later + timedelta(seconds=10))
        )
        assert db.get(SourceState, "booking").observed_at == observed

    with Session(reporting_store) as db, db.begin():
        state = db.get(SourceState, "booking")
        assert state.checkpoint_version == 2
        assert state.checkpoint_at == state.verified_at == later
        assert state.projection_count == 0
        assert state.projection_sha256 == digest_facts(())
        assert list(db.scalars(select(InboxRecord.event_id))) == [str(full.event_id)]


def test_heartbeat_requires_existing_source_and_valid_identity(reporting_store):
    generation = uuid4()
    heartbeat = signal("booking", generation, 1, STAMP)
    with Session(reporting_store) as db, db.begin():
        projection.receive(db, heartbeat)
        assert db.get(SourceState, "booking") is None
        projection.source_state(db, "booking", generation)
        projection.receive(db, heartbeat)

    new_time = (STAMP + timedelta(seconds=10)).isoformat()
    for event in (
        heartbeat.model_copy(update={"producer": "reporting-source:payment"}),
        heartbeat.model_copy(update={"aggregate_id": "booking:checkpoint"}),
        heartbeat.model_copy(update={"data": {**heartbeat.data, "source": "unknown"}}),
        heartbeat.model_copy(
            update={"data": {**heartbeat.data, "as_of": "2026-11-30"}}
        ),
        signal("booking", uuid4(), 1, STAMP),
        heartbeat.model_copy(
            update={"data": {**heartbeat.data, "as_of": new_time, "count": 1}}
        ),
        signal("booking", generation, 1, STAMP, [{"unexpected": "fact"}], full=True),
    ):
        with pytest.raises(ValueError), Session(reporting_store) as db, db.begin():
            projection.receive(db, event)

    with Session(reporting_store) as db:
        state = db.get(SourceState, "booking")
        assert state.checkpoint_at == state.verified_at == STAMP
        assert list(db.scalars(select(InboxRecord.event_id))) == []


def test_heartbeat_can_initialize_digest_cache_for_existing_checkpoint(reporting_store):
    generation = uuid4()
    with Session(reporting_store) as db, db.begin():
        state = projection.source_state(db, "booking", generation)
        state.checkpoint_version = 5
        state.checkpoint_at = state.verified_at = STAMP

    later = STAMP + timedelta(seconds=10)
    with Session(reporting_store) as db, db.begin():
        projection.receive(db, signal("booking", generation, 5, later))
        state = db.get(SourceState, "booking")
        assert state.checkpoint_version == 5
        assert state.checkpoint_at == state.verified_at == later
        assert state.projection_count == state.checkpoint_count == 0
        assert state.projection_sha256 == state.checkpoint_sha256 == digest_facts(())


def test_late_fact_invalidates_cache_and_next_matching_heartbeat_recovers(
    reporting_store, monkeypatch
):
    generation = uuid4()
    fact = Fact(
        source="catalog",
        generation=generation,
        kind="film",
        key="5",
        version=1,
        changed_at=STAMP,
        deleted=False,
        payload={"id": 5, "title": "Film"},
    )
    later = STAMP + timedelta(seconds=10)
    wire_fact = fact.model_dump(mode="json")
    changed = signal("catalog", generation, 2, later, [wire_fact])
    with Session(reporting_store) as db, db.begin():
        projection.receive(db, signal("catalog", generation, 1, STAMP, full=True))
        projection.receive(db, changed)
        state = db.get(SourceState, "catalog")
        assert state.verified_at is None
        assert state.projection_count == 0

    scans = []
    digest = projection.source_digest

    def track_scan(db, source):
        scans.append(source)
        return digest(db, source)

    monkeypatch.setattr(projection, "source_digest", track_scan)
    with Session(reporting_store) as db, db.begin():
        assert projection.apply(db, fact) == "applied"
        projection.receive(db, changed)
        state = db.get(SourceState, "catalog")
        assert state.projection_count is None
        assert state.verified_at is None

    recovered = later + timedelta(seconds=10)
    with Session(reporting_store) as db, db.begin():
        projection.receive(db, signal("catalog", generation, 2, recovered, [wire_fact]))
        assert projection.apply(db, fact) == "duplicate"
    with Session(reporting_store) as db, db.begin():
        state = db.get(SourceState, "catalog")
        assert state.verified_at == recovered
        assert state.projection_count == 1
        assert state.projection_sha256 == digest_facts([wire_fact])
        projection.receive(
            db,
            signal(
                "catalog", generation, 2, recovered + timedelta(seconds=10), [wire_fact]
            ),
        )
    assert scans == ["catalog"]


def test_empty_bootstrap_invalidates_projection_cache(reporting_store):
    generation = uuid4()
    with Session(reporting_store) as db, db.begin():
        projection.receive(db, signal("review", generation, 1, STAMP, full=True))
    manifest = dict(
        snapshot_id=str(uuid4()),
        source="review",
        generation=str(generation),
        as_of=STAMP.isoformat(),
        count=0,
        sha256=digest_facts(()),
    )
    with httpx.Client(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, json=manifest))
    ) as http:
        bootstrap(reporting_store, Settings(), "review", http)

    with Session(reporting_store) as db, db.begin():
        state = db.get(SourceState, "review")
        assert state.bootstrapped
        assert state.verified_at is None
        assert state.projection_count is None
        assert state.projection_sha256 is None
        assert state.checkpoint_version == 1
        later = STAMP + timedelta(seconds=10)
        projection.receive(db, signal("review", generation, 1, later))
        assert state.verified_at == later


def test_stale_buffered_heartbeat_uses_producer_time_and_fresh_heartbeat_recovers(
    reporting_store, monkeypatch
):
    current = STAMP + timedelta(seconds=61)
    monkeypatch.setattr(reports, "now", lambda: current)
    generations = {source: uuid4() for source in SOURCES}
    with Session(reporting_store) as db, db.begin():
        for source, generation in generations.items():
            state = projection.source_state(db, source, generation)
            state.bootstrapped = True
            state.snapshot_at = STAMP
            as_of = STAMP if source == "booking" else current
            projection.receive(db, signal(source, generation, 1, as_of))
        filters = Filters(start_date=STAMP.date(), end_date=STAMP.date())
        delayed = reports.report(db, filters)
        assert delayed["as_of"] == STAMP
        assert delayed["watermarks"]["booking"]["checkpoint_at"] == STAMP
        assert delayed["stale"]
        projection.receive(db, signal("booking", generations["booking"], 1, current))
        recovered = reports.report(db, filters)
        assert recovered["as_of"] == current
        assert not recovered["stale"]
