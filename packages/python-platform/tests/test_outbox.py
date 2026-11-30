from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
import sys
from threading import Event

import pytest
from sqlalchemy import event as sql_event, func, select
from sqlalchemy.orm import Session

from cinema_platform import outbox
from cinema_platform.events import EventEnvelope, OutboxRecord, ReplayAudit, utcnow
from cinema_platform.outbox import enqueue, relay_one, replay

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "services/notification-service/tests"))
from notification_test_support import store  # noqa: E402,F401


def event(aggregate_id="test:1"):
    return EventEnvelope(event_type="ExampleCommitted.v1", producer="test", aggregate_id=aggregate_id, aggregate_version=1, correlation_id="test", data={"value": "immutable"})


def test_rolled_back_outbox_is_never_published_and_unconfirmed_publish_remains_retryable(store):
    value = event()
    with Session(store) as db:
        enqueue(db, value, "public")
        db.rollback()
    assert not relay_one(store, lambda *args: pytest.fail("Uncommitted event published"))
    with Session(store) as db, db.begin():
        enqueue(db, value, "public")
    def fail(*args):
        raise ConnectionError("private AMQP URL")
    relay_one(store, fail, max_attempts=1)
    with Session(store) as db, db.begin():
        row = db.get(OutboxRecord, str(value.event_id))
        assert row.status == "BLOCKED" and row.last_error == "ConnectionError"
        replay(db, row.event_id, "test-operator", "Broker repaired")
    sent = []
    relay_one(store, lambda *args: sent.append(args))
    with Session(store) as db:
        assert db.get(OutboxRecord, str(value.event_id)).status == "PUBLISHED"
        assert db.scalar(select(func.count()).select_from(ReplayAudit)) == 1
    assert len(sent) == 1


def test_publish_confirmed_but_db_commit_lost_replays_same_event_id(store):
    value, published = event(), []
    with Session(store) as db, db.begin():
        enqueue(db, value, "public")

    def broken_commit(session):
        if published:
            raise RuntimeError("simulate process failure after broker confirm")

    sql_event.listen(Session, "before_commit", broken_commit)
    try:
        with pytest.raises(RuntimeError):
            relay_one(store, lambda destination, event: published.append(str(event.event_id)))
    finally:
        sql_event.remove(Session, "before_commit", broken_commit)

    with Session(store) as db, db.begin():
        row = db.get(OutboxRecord, str(value.event_id))
        assert row.status == "PUBLISHING" and row.attempts == 1 and row.published_at is None
        assert row.lease_until > utcnow()
        row.lease_until = utcnow() - timedelta(seconds=1)
    relay_one(store, lambda destination, event: published.append(str(event.event_id)))
    assert published == [str(value.event_id)] * 2


@pytest.mark.parametrize(("prior_attempts", "delay"), [(0, 2), (8, 300)])
def test_failed_publish_releases_lease_and_preserves_backoff(store, monkeypatch, prior_attempts, delay):
    value = event()
    event_id = str(value.event_id)
    with Session(store) as db, db.begin():
        enqueue(db, value, "public").attempts = prior_attempts
    clock = utcnow()
    monkeypatch.setattr(outbox, "utcnow", lambda: clock)

    def fail(*_):
        raise ConnectionError("private AMQP URL")

    assert relay_one(store, fail)
    with Session(store) as db:
        row = db.get(OutboxRecord, event_id)
        assert row.status == "PENDING" and row.attempts == prior_attempts + 1
        assert row.available_at == clock + timedelta(seconds=delay)
        assert row.last_error == "ConnectionError" and row.published_at is None
        assert row.lease_token is None and row.lease_until is None
    assert not relay_one(store, lambda *_: pytest.fail("Backoff has not elapsed"))

    clock += timedelta(seconds=delay)
    sent = []
    assert relay_one(store, lambda _, envelope: sent.append(envelope.event_id))
    assert sent == [value.event_id]


def test_waiting_for_confirmation_releases_connection_and_other_rows_remain_claimable(store, monkeypatch):
    first, second = event(), event("test:2")
    with Session(store) as db, db.begin():
        enqueue(db, first, "public")
        enqueue(db, second, "notification")
    clock = utcnow()
    monkeypatch.setattr(outbox, "utcnow", lambda: clock)
    started, release = Event(), Event()
    both = []

    def slow_publish(destination, envelope):
        both.append((destination, envelope.event_id))
        started.set()
        if not release.wait(10):
            raise TimeoutError

    with ThreadPoolExecutor(max_workers=1) as pool:
        first_worker = pool.submit(relay_one, store, slow_publish)
        try:
            assert started.wait(10)
            assert store.pool.checkedout() == 0
            with Session(store) as db:
                row = db.get(OutboxRecord, str(first.event_id))
                assert row.status == "PUBLISHING" and row.attempts == 1 and row.lease_token
                assert row.lease_until == clock + timedelta(seconds=60)
            assert relay_one(store, lambda destination, envelope: both.append((destination, envelope.event_id)))
            assert not relay_one(store, lambda *_: pytest.fail("Live lease was reclaimed"))
        finally:
            release.set()
        assert first_worker.result(timeout=10)

    assert both == [("public", first.event_id), ("notification", second.event_id)]
    with Session(store) as db:
        assert set(db.scalars(select(OutboxRecord.status))) == {"PUBLISHED"}


@pytest.mark.parametrize("late_failure", [False, True])
def test_stale_finalizer_cannot_touch_reclaimed_lease(store, late_failure):
    value = event()
    event_id = str(value.event_id)
    with Session(store) as db, db.begin():
        enqueue(db, value, "public")
    first_started, first_release = Event(), Event()
    second_started, second_release = Event(), Event()
    published = []

    def first_publish(_, envelope):
        published.append(envelope.event_id)
        first_started.set()
        if not first_release.wait(10) or late_failure:
            raise ConnectionError

    def second_publish(_, envelope):
        published.append(envelope.event_id)
        second_started.set()
        if not second_release.wait(10):
            raise TimeoutError

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_worker = pool.submit(relay_one, store, first_publish)
        try:
            assert first_started.wait(10)
            with Session(store) as db, db.begin():
                row = db.get(OutboxRecord, event_id)
                original_token = row.lease_token
                row.lease_until = utcnow() - timedelta(seconds=1)
            assert not relay_one(store, lambda *_: pytest.fail("Wrong event type"), event_types=["Other.v1"])
            second_worker = pool.submit(relay_one, store, second_publish)
            assert second_started.wait(10)
            first_release.set()
            assert first_worker.result(timeout=10)
            with Session(store) as db:
                row = db.get(OutboxRecord, event_id)
                assert row.status == "PUBLISHING" and row.attempts == 2
                assert row.lease_token != original_token and row.lease_until > utcnow()
                assert row.last_error is None and row.published_at is None
        finally:
            first_release.set()
            second_release.set()
        assert second_worker.result(timeout=10)

    assert published == [value.event_id, value.event_id]
    with Session(store) as db:
        row = db.get(OutboxRecord, event_id)
        assert row.status == "PUBLISHED" and row.published_at is not None
        assert row.lease_token is None and row.lease_until is None


def test_final_abandoned_attempt_blocks_and_allows_audited_replay(store):
    value = event()
    event_id = str(value.event_id)
    with Session(store) as db, db.begin():
        enqueue(db, value, "public")

    def crash(*_):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        relay_one(store, crash, max_attempts=1)
    with Session(store) as db, db.begin():
        row = db.get(OutboxRecord, event_id)
        with pytest.raises(ValueError, match="relay owns"):
            replay(db, event_id, "operator", "Verify broker delivery")
        row.lease_until = utcnow() - timedelta(seconds=1)
    with Session(store) as db, db.begin():
        with pytest.raises(ValueError, match="relay owns"):
            replay(db, event_id, "operator", "Verify broker delivery")

    assert relay_one(store, lambda *_: pytest.fail("No attempts left"), max_attempts=1)
    with Session(store) as db, db.begin():
        row = db.get(OutboxRecord, event_id)
        assert row.status == "BLOCKED" and row.last_error == "PublishLeaseExpired"
        assert row.lease_token is None and row.lease_until is None
        replay(db, event_id, "operator", "Verify broker delivery")
        assert row.status == "PENDING" and row.attempts == 0
        assert db.scalar(select(func.count()).select_from(ReplayAudit)) == 1
