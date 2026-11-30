"""Exercise the checkpoint-to-heartbeat handoff through PostgreSQL and RabbitMQ."""

import json
import os
from datetime import datetime, timedelta

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from cinema_platform.broker import Publisher, connect
from cinema_platform.events import EventEnvelope, InboxRecord, OutboxRecord, utcnow
from cinema_platform.outbox import relay_one
from cinema_platform.reporting import checkpoint, publish_heartbeat
from cinema_platform.reporting_retention import main as retention_main
from reporting_service.models import SourceState
from reporting_service.projection import receive
from test_reporting import reporting_delivery


def test_idle_heartbeat_verifies_after_latest_checkpoint_is_pruned(
    booking_store, reporting_store, monkeypatch, capsys
):
    source_url = os.environ.get("TEST_AMQP_REPORTING_BOOKING")
    operator_url = os.environ.get("TEST_AMQP_OPERATOR_PUBLIC")
    if not source_url or not operator_url:
        pytest.skip("Isolated RabbitMQ is required")

    publisher = Publisher(source_url, source_url)
    operator = connect(operator_url)
    try:
        channel = operator.channel()

        def receive_published(event):
            method, body = reporting_delivery(channel, event.event_id)
            decoded = EventEnvelope.model_validate_json(body)
            assert decoded == event
            with Session(reporting_store) as db, db.begin():
                receive(db, decoded)
            channel.basic_ack(method.delivery_tag)

        published = []

        def publish(destination, event):
            publisher(destination, event)
            published.append(event)

        assert checkpoint(booking_store, "booking")
        assert relay_one(booking_store, publish, event_types=["ReportCheckpoint.v1"])
        full = published.pop()
        receive_published(full)

        assert not checkpoint(booking_store, "booking")
        assert publish_heartbeat(booking_store, "booking", publish)
        first_heartbeat = published.pop()
        receive_published(first_heartbeat)

        with booking_store.begin() as conn:
            conn.execute(
                update(OutboxRecord)
                .where(OutboxRecord.event_id == str(full.event_id))
                .values(published_at=utcnow() - timedelta(days=31))
            )
        monkeypatch.setenv(
            "REPORT_SOURCE_DATABASE_URL",
            os.environ["BOOKING_DATABASE_URL"],
        )
        retention_main(
            ["source", "--outbox-days", "30", "--snapshot-days", "7", "--apply"]
        )
        counts = json.loads(capsys.readouterr().out)["tables"]
        assert counts["outbox_events"]["deleted"] == 1

        assert not checkpoint(booking_store, "booking")
        assert publish_heartbeat(booking_store, "booking", publish)
        heartbeat = published.pop()
        assert heartbeat.event_type == "ReportHeartbeat.v1"
        assert heartbeat.aggregate_version == full.aggregate_version
        assert heartbeat.data["sha256"] == full.data["sha256"]
        receive_published(heartbeat)

        with Session(booking_store) as db:
            assert db.scalar(select(func.count()).select_from(OutboxRecord)) == 0
        with Session(reporting_store) as db:
            state = db.get(SourceState, "booking")
            assert state.verified_at == state.checkpoint_at
            assert state.verified_at == datetime.fromisoformat(heartbeat.data["as_of"])
            assert db.scalar(select(func.count()).select_from(InboxRecord)) == 1
    finally:
        publisher.close()
        operator.close()
