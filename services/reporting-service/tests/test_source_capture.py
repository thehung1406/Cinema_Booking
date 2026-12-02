from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlmodel import Session

from booking_service import bookings, reservations
from cinema_platform import reporting
from cinema_platform.auth import hash_service_key
from cinema_platform.outbox import relay_one
from test_booking import request

FACT = "ReportFactChanged.v1"
CHECKPOINT = "ReportCheckpoint.v1"


def test_empty_source_and_idle_restart_only_publish_cached_heartbeats(
    booking_store, monkeypatch
):
    source = "booking"
    sent = []

    def publish(destination, envelope):
        assert destination == "public"
        assert booking_store.pool.checkedout() == 0
        sent.append(envelope)

    assert not reporting.publish_heartbeat(booking_store, source, publish)
    assert reporting.checkpoint(booking_store, source)
    assert not reporting.publish_heartbeat(booking_store, source, publish)
    assert relay_one(booking_store, publish, event_types=[CHECKPOINT])
    full = sent[0]
    initial = reporting.Checkpoint.model_validate(full.data)
    assert initial.count == 0
    assert initial.sha256 == reporting.digest_facts([])

    # Reconnect using only persisted state and detect any idle full-table reads.
    booking_store.dispose()
    monkeypatch.setattr(reporting, "digest_facts", lambda _: pytest.fail("Idle digest"))

    def check_idle_statement(conn, cursor, statement, params, context, executemany):
        assert "reporting_export" not in statement
        assert "report_source_facts" not in statement

    event.listen(booking_store, "before_cursor_execute", check_idle_statement)
    try:
        for _ in range(3):
            assert reporting.materialize(booking_store, source) == 0
            assert not reporting.checkpoint(booking_store, source)
            assert reporting.publish_heartbeat(booking_store, source, publish)
    finally:
        event.remove(booking_store, "before_cursor_execute", check_idle_statement)

    watermarks = [initial.as_of]
    for envelope in sent[1:]:
        assert envelope.event_type == "ReportHeartbeat.v1"
        assert envelope.producer == "reporting-source:booking"
        assert envelope.aggregate_id == "booking:heartbeat"
        assert envelope.aggregate_version == full.aggregate_version == 1
        heartbeat = reporting.Heartbeat.model_validate(envelope.data)
        assert heartbeat.model_dump(exclude={"as_of"}) == initial.model_dump(
            exclude={"as_of"}
        )
        watermarks.append(heartbeat.as_of)
    assert watermarks == sorted(set(watermarks))
    with booking_store.connect() as conn:
        assert conn.execute(
            text("SELECT event_type FROM outbox_events")
        ).scalars().all() == [CHECKPOINT]


def test_checkpoint_waits_for_published_facts_and_rolls_back_with_outbox(
    ready, monkeypatch
):
    def fail_enqueue(*args):
        raise RuntimeError("Outbox failure")

    source = "booking"
    with Session(ready) as db:
        reservations.hold(db,1,[1,2],1)
        bookings.create(db,request(),1,'checkpoint')
    assert not reporting.checkpoint(ready, source)
    with monkeypatch.context() as patch:
        patch.setattr(reporting, "enqueue", fail_enqueue)
        with pytest.raises(RuntimeError, match="Outbox failure"):
            reporting.materialize(ready, source)
    with ready.connect() as conn:
        assert (
            conn.execute(text("SELECT count(*) FROM report_source_facts")).scalar_one()
            == 0
        )
        assert (
            conn.execute(
                text("SELECT count(*) FROM report_dirty WHERE pending")
            ).scalar_one()
            > 0
        )

    materialized = reporting.materialize(ready, source)
    assert materialized > 0 and not reporting.checkpoint(ready, source)
    while relay_one(ready, lambda *_: None, event_types=[FACT]):
        pass
    with monkeypatch.context() as patch:
        patch.setattr(reporting, "enqueue", fail_enqueue)
        with pytest.raises(RuntimeError, match="Outbox failure"):
            reporting.checkpoint(ready, source)
    with ready.connect() as conn:
        assert conn.execute(text("""
            SELECT checkpoint,needs_checkpoint,last_checkpoint_count,last_checkpoint_sha256
            FROM report_source_state WHERE id=1
        """)).one() == (0, True, None, None)

    assert reporting.checkpoint(ready, source)
    assert not reporting.checkpoint(ready, source)
    with ready.connect() as conn:
        checkpoint = conn.execute(text("""
            SELECT payload FROM outbox_events WHERE event_type='ReportCheckpoint.v1'
        """)).scalar_one()
        assert checkpoint["data"]["count"] == materialized
        assert checkpoint["aggregate_version"] == 1


def test_checkpoint_watermark_precedes_business_write_during_digest(
    booking_store, monkeypatch
):
    source = "booking"
    digest_facts = reporting.digest_facts
    dirty_at = None

    def digest_after_touch(rows):
        nonlocal dirty_at
        with booking_store.begin() as conn:
            conn.execute(text("SELECT report_touch('booking','late')"))
            dirty_at = conn.execute(text("SELECT clock_timestamp()")).scalar_one()
        return digest_facts(rows)

    with monkeypatch.context() as patch:
        patch.setattr(reporting, "digest_facts", digest_after_touch)
        assert reporting.checkpoint(booking_store, source)
    sent = []
    assert relay_one(
        booking_store,
        lambda _, envelope: sent.append(envelope),
        event_types=[CHECKPOINT],
    )
    assert reporting.Checkpoint.model_validate(sent[0].data).as_of < dirty_at
    assert sent[0].data["count"] == 0
    assert not reporting.publish_heartbeat(
        booking_store, source, lambda *_: pytest.fail("Dirty")
    )
    assert reporting.materialize(booking_store, source) == 1
    assert not reporting.checkpoint(booking_store, source)
    assert relay_one(booking_store, lambda *_: None, event_types=[FACT])
    assert reporting.checkpoint(booking_store, source)
    assert relay_one(
        booking_store,
        lambda _, envelope: sent.append(envelope),
        event_types=[CHECKPOINT],
    )
    assert sent[1].aggregate_version == 2
    assert sent[1].data["count"] == 1


@pytest.mark.parametrize("booking_store", ["booking_005"], indirect=True)
def test_capture_upgrade_preserves_checkpoint_and_seeds_untracked_import(booking_store):
    with booking_store.begin() as conn:
        conn.execute(text("""
            INSERT INTO booking_sales_configurations(
                showtime_id, sales_version, digest, film_id, room_id, theater_id,
                show_date, start_time, end_time, status, snapshot, imported_at
            ) VALUES (
                1, 1, :digest, 2000001, 2000003, 2000004,
                CURRENT_DATE + 5, TIME '18:00', TIME '20:00', 'ACTIVE',
                CAST(:snapshot AS jsonb), CURRENT_TIMESTAMP
            )
        """), {"digest": "a" * 64, "snapshot": '{"seats":[{"id":1,"status":"ACTIVE"}]}'})
        conn.execute(text("""
            INSERT INTO booking_sales_gates(showtime_id, sales_version, epoch, action, is_open)
            VALUES (1, 1, 3, 'OPEN', true)
        """))
        conn.execute(text("DELETE FROM report_dirty WHERE kind='config'"))
        conn.execute(text("UPDATE report_source_state SET checkpoint=6 WHERE id=1"))
        before = conn.execute(
            text("SELECT generation FROM report_source_state")
        ).scalar_one()
    booking_ini = (
        Path(__file__).resolve().parents[2] / "booking-service" / "alembic.ini"
    )
    command.upgrade(Config(str(booking_ini)), "head")
    with booking_store.connect() as conn:
        assert conn.execute(
            text("SELECT generation,checkpoint FROM report_source_state")
        ).one() == (before, 6)
        assert conn.execute(text("""
            SELECT pending FROM report_dirty WHERE kind='config' AND key='1:1'
        """)).scalar_one()


def test_on_demand_snapshot_repairs_missing_key_and_pages_frozen_manifest(ready):
    with Session(ready) as db:
        reservations.hold(db, 1, [1, 2], 1)
        bookings.create(db, request(), 1, "snapshot-seed")
    with ready.begin() as conn:
        conn.execute(text("DELETE FROM report_dirty WHERE kind='booking'"))
    assert reporting.materialize(ready, "booking") == 0
    with ready.connect() as conn:
        assert not conn.execute(text("""
            SELECT EXISTS (SELECT 1 FROM report_source_facts WHERE kind='booking')
        """)).scalar_one()
    manifest = reporting.snapshot(ready, "booking")
    key = "isolated-report-export-key-for-test"
    app = FastAPI()
    app.include_router(reporting.source_router(ready, {"reporting": hash_service_key(key)}, "booking"))
    path = f"/internal/v1/reporting/snapshots/{manifest['snapshot_id']}"
    with TestClient(app, headers={"X-Service-Key": key}) as client:
        first = client.get(path, params={"limit": 1}).json()
        rest = client.get(path, params={"after": first["next_cursor"]}).json()
        rows = first["items"] + rest["items"]
        assert any(row["kind"] == "booking" for row in rows)
        assert reporting.digest_facts(rows) == manifest["sha256"]
        assert client.get(path, params={"after": rest["next_cursor"]}).json() == {
            "items": [],
            "next_cursor": rest["next_cursor"],
        }
        with ready.begin() as conn:
            conn.execute(
                text("DELETE FROM report_snapshots WHERE id=:id"),
                {
                    "id": manifest["snapshot_id"],
                },
            )
        assert client.get(path).status_code == 404
