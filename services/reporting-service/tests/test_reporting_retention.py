from datetime import datetime, timedelta, timezone
import json
import os
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event, inspect, select, text
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import Session

from cinema_platform import reporting_retention as retention
from cinema_platform.auth import hash_service_key
from cinema_platform.events import EventEnvelope, InboxRecord, OutboxRecord, ReplayAudit
from cinema_platform.reporting import Fact, digest_facts, source_router
from reporting_service.models import Projection, SourceState
from reporting_service.projection import receive

NOW = datetime(2026, 1, 15, 14, tzinfo=timezone.utc)
CONSUMER = "reporting.facts.v1"
SOURCE_ARGS = ("source", "--outbox-days", "30", "--snapshot-days", "7")
REPORTING_ARGS = ("reporting", "--inbox-days", "30")


def ago(days):
    return NOW - timedelta(days=days)


def run_cli(monkeypatch, capsys, args):
    monkeypatch.setattr(retention, "utcnow", lambda: NOW)
    retention.main(args)
    return json.loads(capsys.readouterr().out)


def add_outbox(db, **overrides):
    event_id = str(uuid4())
    values = dict(
        event_id=event_id,
        event_type="ReportFactChanged.v1",
        aggregate_id=event_id,
        aggregate_version=1,
        payload={},
        destination="public",
        status="PUBLISHED",
        created_at=ago(60),
        published_at=ago(31),
    )
    db.add(OutboxRecord(**(values | overrides)))
    return event_id


def add_snapshot(conn, stamp, count):
    sid = uuid4()
    conn.execute(
        text(
            """INSERT INTO report_snapshots(id, generation, created_at, row_count, sha256)
                VALUES (:id, :generation, :stamp, :count, :sha256)"""
        ),
        {
            "id": sid,
            "generation": uuid4(),
            "stamp": stamp,
            "count": count,
            "sha256": "0" * 64,
        },
    )
    if count:
        conn.execute(
            text(
                """INSERT INTO report_snapshot_rows(snapshot_id, ordinal, fact)
                    VALUES (:id, :ordinal, jsonb_build_object('ordinal', CAST(:ordinal AS integer)))"""
            ),
            [{"id": sid, "ordinal": ordinal} for ordinal in range(count)],
        )
    return sid


@pytest.mark.parametrize(
    "args",
    [
        ("source", "--outbox-days", "30"),
        ("source", "--snapshot-days", "7"),
        ("reporting",),
        ("reporting", "--inbox-days", "0"),
        ("reporting", "--inbox-days", "-1"),
        ("reporting", "--inbox-days", "1.5"),
        ("reporting", "--inbox-days", "1000000000000000000"),
    ],
)
def test_cli_requires_valid_explicit_windows(args):
    with pytest.raises(SystemExit) as error:
        retention.main(args)
    assert error.value.code == 2


def test_cli_uses_only_selected_database_and_redacts_connection_errors(
    monkeypatch, capsys
):
    source_url = "postgresql://source-owner:source-password@source-db/source"
    reporting_url = (
        "postgresql://reporting-owner:reporting-password@reporting-db/reporting"
    )
    monkeypatch.setenv("REPORT_SOURCE_DATABASE_URL", source_url)
    monkeypatch.setenv("REPORTING_DATABASE_URL", reporting_url)
    seen = []

    def fail(url, **kwargs):
        seen.append(url)
        raise ArgumentError(f"Invalid test URL {url}")

    monkeypatch.setattr(retention, "create_engine", fail)
    for args in (SOURCE_ARGS, REPORTING_ARGS):
        with pytest.raises(SystemExit) as error:
            retention.main(args)
        assert error.value.code == 1
        assert capsys.readouterr().err == "Retention failed (ArgumentError).\n"
    assert seen == [source_url, reporting_url]


def test_source_prunes_only_expired_reporting_publications_and_snapshots(
    booking_store, monkeypatch, capsys
):
    monkeypatch.setenv("REPORT_SOURCE_DATABASE_URL", os.environ["BOOKING_DATABASE_URL"])
    with Session(booking_store) as db, db.begin():
        expired_fact = add_outbox(db)
        expired_checkpoint = add_outbox(db, event_type="ReportCheckpoint.v1")
        kept = {
            add_outbox(db, status="PENDING"),
            add_outbox(
                db, status="PUBLISHING", lease_token=str(uuid4()), lease_until=NOW
            ),
            add_outbox(db, status="BLOCKED"),
            add_outbox(db, event_type="BookingConfirmed.v1"),
            add_outbox(db, destination="notification"),
            add_outbox(db, published_at=None),
            add_outbox(db, published_at=ago(30)),
            add_outbox(db, published_at=ago(1)),
        }
        db.add(
            ReplayAudit(
                record_id=expired_fact,
                actor="operator",
                reason="retry",
                created_at=ago(40),
            )
        )

    with booking_store.begin() as conn:
        expired_snapshot = add_snapshot(conn, ago(8), 2)
        retained_snapshots = {
            add_snapshot(conn, ago(7), 1),
            add_snapshot(conn, ago(6), 1),
        }
        conn.execute(text("SELECT report_touch('booking', 'expired-tombstone')"))
        conn.execute(
            text(
                """INSERT INTO report_source_facts(kind, key, version, changed_at, deleted, payload)
                             VALUES ('booking', 'expired-tombstone', 1, :stamp, true, '{}')"""
            ),
            {"stamp": ago(60)},
        )
        source_state = conn.execute(
            text("SELECT * FROM report_source_state WHERE id=1")
        ).one()

    dry = run_cli(monkeypatch, capsys, SOURCE_ARGS)
    assert dry == {
        "target": "source",
        "mode": "dry-run",
        "tables": {
            "outbox_events": {"cutoff": ago(30).isoformat(), "eligible": 2},
            "report_snapshots": {"cutoff": ago(7).isoformat(), "eligible": 1},
        },
    }
    with Session(booking_store) as db:
        assert set(db.scalars(select(OutboxRecord.event_id))) == kept | {
            expired_fact,
            expired_checkpoint,
        }
        assert (
            expired_snapshot
            in db.execute(text("SELECT id FROM report_snapshots")).scalars().all()
        )
        assert (
            db.execute(text("SELECT count(*) FROM report_snapshot_rows")).scalar_one()
            == 4
        )

    result = run_cli(monkeypatch, capsys, (*SOURCE_ARGS, "--apply"))
    assert result["mode"] == "apply"
    assert result["tables"] == {
        "outbox_events": {"cutoff": ago(30).isoformat(), "deleted": 2},
        "report_snapshots": {"cutoff": ago(7).isoformat(), "deleted": 1},
    }
    with Session(booking_store) as db:
        assert set(db.scalars(select(OutboxRecord.event_id))) == kept
        assert (
            set(db.execute(text("SELECT id FROM report_snapshots")).scalars())
            == retained_snapshots
        )
        assert (
            set(
                db.execute(
                    text("SELECT snapshot_id FROM report_snapshot_rows")
                ).scalars()
            )
            == retained_snapshots
        )
        assert db.scalars(select(ReplayAudit.record_id)).one() == expired_fact
        assert (
            db.execute(text("SELECT * FROM report_source_state WHERE id=1")).one()
            == source_state
        )
        assert (
            db.execute(
                text("SELECT version FROM report_dirty WHERE key='expired-tombstone'")
            ).scalar_one()
            == 1
        )
        assert db.execute(
            text(
                "SELECT deleted, version FROM report_source_facts WHERE key='expired-tombstone'"
            )
        ).one() == (True, 1)

    assert all(
        table["deleted"] == 0
        for table in run_cli(monkeypatch, capsys, (*SOURCE_ARGS, "--apply"))[
            "tables"
        ].values()
    )
    indices = inspect(booking_store)
    assert "ix_reporting_outbox_published_at" in {
        i["name"] for i in indices.get_indexes("outbox_events")
    }
    assert "ix_reporting_snapshots_created_at" in {
        i["name"] for i in indices.get_indexes("report_snapshots")
    }


def test_concurrent_cleanup_skips_locked_candidate_and_retries_next_run(booking_store):
    with Session(booking_store) as db, db.begin():
        locked = add_outbox(db, published_at=ago(60))
        unlocked = add_outbox(db)
    with booking_store.begin() as holder:
        holder.execute(
            select(OutboxRecord.event_id)
            .where(OutboxRecord.event_id == locked)
            .with_for_update()
        )

        def limit_wait(conn):
            conn.exec_driver_sql("SET LOCAL lock_timeout = '2s'")

        event.listen(booking_store, "begin", limit_wait)
        try:
            assert (
                retention.delete_expired(booking_store, retention.OUTBOX, ago(30)) == 1
            )
        finally:
            event.remove(booking_store, "begin", limit_wait)
        assert (
            holder.scalar(
                select(OutboxRecord.event_id).where(OutboxRecord.event_id == unlocked)
            )
            is None
        )
        assert holder.scalar(select(OutboxRecord.event_id)) == locked
    assert retention.delete_expired(booking_store, retention.OUTBOX, ago(30)) == 1


def test_snapshot_page_stays_consistent_when_cleanup_races(booking_store):
    with booking_store.begin() as conn:
        old = add_snapshot(conn, ago(8), 3)
        empty = add_snapshot(conn, NOW, 0)

    app = FastAPI()
    key = "test-retention-key-with-at-least-32-characters"
    app.include_router(source_router(booking_store, {"reporting": hash_service_key(key)}, "booking"))
    client = TestClient(app, headers={"X-Service-Key": key})
    prefix = "/internal/v1/reporting/snapshots/"
    cleaned = False

    def expire_after_read(conn, cursor, statement, parameters, context, executemany):
        nonlocal cleaned
        if (
            not cleaned
            and "report_snapshots" in statement
            and statement.lstrip().upper().startswith("SELECT")
        ):
            cleaned = True
            assert (
                retention.delete_expired(booking_store, retention.SNAPSHOTS, ago(7))
                == 1
            )

    event.listen(booking_store, "after_cursor_execute", expire_after_read)
    try:
        page = client.get(f"{prefix}{old}", params={"limit": 2})
    finally:
        event.remove(booking_store, "after_cursor_execute", expire_after_read)
    assert cleaned and page.status_code == 200
    assert page.json() == {"items": [{"ordinal": 0}, {"ordinal": 1}], "next_cursor": 1}
    assert client.get(f"{prefix}{old}", params={"after": 1}).status_code == 404
    assert client.get(f"{prefix}{empty}", params={"after": 3}).json() == {
        "items": [],
        "next_cursor": 3,
    }


def test_reporting_prunes_only_aged_reporting_inbox_and_retains_replay_guards(
    reporting_store, monkeypatch, capsys
):
    generation = uuid4()

    def fact(version, deleted):
        value = Fact(
            source="catalog",
            generation=generation,
            kind="film",
            key="1",
            version=version,
            changed_at=ago(35),
            deleted=deleted,
            payload={} if deleted else {"id": 1},
        )
        return EventEnvelope(
            event_type="ReportFactChanged.v1",
            producer="reporting-source:catalog",
            aggregate_id="catalog:film:1",
            aggregate_version=version,
            correlation_id="test-retention",
            data=value.model_dump(mode="json"),
        )

    old_fact, tombstone = fact(1, False), fact(2, True)
    checkpoint = EventEnvelope(
        event_type="ReportCheckpoint.v1",
        producer="reporting-source:catalog",
        aggregate_id="catalog:checkpoint",
        aggregate_version=3,
        correlation_id="test-retention",
        data={
            "source": "catalog",
            "generation": str(generation),
            "count": 1,
            "sha256": digest_facts([tombstone.data]),
            "as_of": ago(35).isoformat(),
        },
    )
    old_id, tombstone_id, checkpoint_id = (
        str(item.event_id) for item in (old_fact, tombstone, checkpoint)
    )
    recent_id = str(uuid4())
    with Session(reporting_store) as db, db.begin():
        for item, stamp in (
            (old_fact, ago(31)),
            (tombstone, ago(30)),
            (checkpoint, ago(31)),
        ):
            assert receive(db, item)
            db.get(InboxRecord, (CONSUMER, str(item.event_id))).processed_at = stamp
        db.add_all(
            [
                InboxRecord(
                    consumer="another.consumer",
                    event_id=old_id,
                    payload_sha256="0" * 64,
                    processed_at=ago(60),
                ),
                InboxRecord(
                    consumer=CONSUMER,
                    event_id=recent_id,
                    payload_sha256="0" * 64,
                    processed_at=NOW,
                ),
                ReplayAudit(
                    record_id=old_id,
                    actor="operator",
                    reason="retry",
                    created_at=ago(40),
                ),
            ]
        )

    dry = run_cli(monkeypatch, capsys, REPORTING_ARGS)
    assert dry == {
        "target": "reporting",
        "mode": "dry-run",
        "tables": {"inbox_events": {"cutoff": ago(30).isoformat(), "eligible": 2}},
    }
    with Session(reporting_store) as db:
        assert db.get(InboxRecord, (CONSUMER, old_id)) is not None
        assert db.get(InboxRecord, (CONSUMER, checkpoint_id)) is not None
    assert run_cli(monkeypatch, capsys, (*REPORTING_ARGS, "--apply"))["tables"] == {
        "inbox_events": {"cutoff": ago(30).isoformat(), "deleted": 2}
    }
    assert (
        run_cli(monkeypatch, capsys, (*REPORTING_ARGS, "--apply"))["tables"][
            "inbox_events"
        ]["deleted"]
        == 0
    )

    with Session(reporting_store) as db, db.begin():
        assert set(db.execute(select(InboxRecord.consumer, InboxRecord.event_id))) == {
            (CONSUMER, tombstone_id),
            (CONSUMER, recent_id),
            ("another.consumer", old_id),
        }
        assert db.scalars(select(ReplayAudit.record_id)).one() == old_id
        assert receive(db, old_fact)
        assert receive(db, checkpoint)
        retained = db.get(Projection, ("catalog", "film", "1"))
        assert (retained.version, retained.deleted) == (2, True)
        state = db.get(SourceState, "catalog")
        assert (
            state.generation,
            state.checkpoint_version,
            state.checkpoint_at,
            state.verified_at,
        ) == (str(generation), 3, ago(35), ago(35))
    assert "ix_reporting_inbox_processed_at" in {
        i["name"] for i in inspect(reporting_store).get_indexes("inbox_events")
    }
