from concurrent.futures import ThreadPoolExecutor
import logging
from pathlib import Path
import sys
from threading import Barrier
from time import sleep
from types import SimpleNamespace
from unittest.mock import Mock, call
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, DisconnectionError, OperationalError, TimeoutError
from sqlalchemy.orm import Session

from cinema_platform import consume
from cinema_platform.consume import RetryableEventError
from cinema_platform.events import EventEnvelope

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "services/notification-service/tests"))
from notification_test_support import store  # noqa: E402,F401


@pytest.fixture
def consumer(monkeypatch):
    connection = Mock(is_open=True)
    channel = connection.channel.return_value
    monkeypatch.setattr(consume, "connect", lambda url: connection)

    def run(engine, receive, messages):
        def start_consuming():
            callback = channel.basic_consume.call_args.kwargs["on_message_callback"]
            for tag, (body, message_id) in enumerate(messages, start=1):
                callback(channel, SimpleNamespace(delivery_tag=tag), SimpleNamespace(message_id=message_id), body)

        channel.start_consuming.side_effect = start_consuming
        consume.consume_queue(engine, "broker-url", "test.events.v1", receive)

    return connection, channel, run


def event():
    return EventEnvelope(
        event_type="TestEvent.v1", producer="test", aggregate_id="test:1",
        aggregate_version=1, correlation_id="test:1", data={"to": "private@example.com"},
    )


def db_error(sqlstate):
    driver_error = Exception("driver diagnostic")
    driver_error.pgcode = sqlstate
    return DBAPIError("SELECT 1", None, driver_error)


def test_rollback_before_retry_heartbeat_wait_and_nack_and_commit_before_ack(consumer):
    connection, channel, run = consumer
    engine = create_engine("sqlite://")
    with engine.begin() as db:
        db.execute(text("CREATE TABLE effects (id INTEGER)"))

    outages = iter([
        RetryableEventError(), OperationalError(None, None, Exception("database unavailable")),
        db_error("40001"), DisconnectionError(), TimeoutError(), None, RetryableEventError(), None,
    ])
    operations = []

    def record(action, value):
        with engine.connect() as db:
            operations.append((action, value, db.scalar(text("SELECT count(*) FROM effects"))))

    def receive(db, _event):
        db.execute(text("INSERT INTO effects VALUES (1)"))
        error = next(outages)
        if error is not None:
            raise error

    connection.sleep.side_effect = lambda delay: record("heartbeat wait", delay)
    channel.basic_nack.side_effect = lambda tag, requeue: record("nack", tag) if requeue else pytest.fail("Expected requeue")
    channel.basic_ack.side_effect = lambda tag: record("ack", tag)
    body = event().model_dump_json().encode()

    try:
        run(engine, receive, [(body, None)] * 8)
    finally:
        engine.dispose()

    assert operations == [
        ("heartbeat wait", 1, 0), ("nack", 1, 0),
        ("heartbeat wait", 2, 0), ("nack", 2, 0),
        ("heartbeat wait", 4, 0), ("nack", 3, 0),
        ("heartbeat wait", 5, 0), ("nack", 4, 0),
        ("heartbeat wait", 5, 0), ("nack", 5, 0),
        ("ack", 6, 1), ("heartbeat wait", 1, 1), ("nack", 7, 1), ("ack", 8, 2),
    ]
    channel.basic_reject.assert_not_called()
    connection.close.assert_called_once()


def test_poison_is_rejected_with_safe_log_metadata(consumer, caplog):
    connection, channel, run = consumer
    valid = event()
    broker_id = uuid4()
    engine = create_engine("sqlite://")

    def reject(_db, _event):
        raise ValueError("bad private@example.com payload")

    try:
        with caplog.at_level(logging.WARNING, logger="cinema.consumer"):
            run(engine, reject, [
                (valid.model_dump_json().encode(), "untrusted header"),
                (b'{"payload": "secret"}', str(broker_id).upper()),
                (b"x" * 256_001, "private@example.com\nforged line"),
            ])
    finally:
        engine.dispose()

    assert channel.basic_reject.call_args_list == [call(tag, requeue=False) for tag in (1, 2, 3)]
    assert caplog.messages == [
        f"event_rejected queue=test.events.v1 event_id={valid.event_id} error_type=ValueError",
        f"event_rejected queue=test.events.v1 event_id={broker_id} error_type=ValidationError",
        "event_rejected queue=test.events.v1 event_id=unknown error_type=ValueError",
    ]
    channel.basic_ack.assert_not_called()
    channel.basic_nack.assert_not_called()
    connection.sleep.assert_not_called()


@pytest.mark.parametrize("error", [RuntimeError("unexpected bug"), db_error("42501")])
def test_unhandled_error_closes_connection_with_delivery_unsettled(consumer, error):
    connection, channel, run = consumer
    engine = create_engine("sqlite://")

    def receive(_db, _event):
        raise error

    try:
        with pytest.raises(type(error)):
            run(engine, receive, [(event().model_dump_json().encode(), None)])
    finally:
        engine.dispose()

    channel.basic_ack.assert_not_called()
    channel.basic_nack.assert_not_called()
    channel.basic_reject.assert_not_called()
    connection.close.assert_called_once()


def test_once_concurrent_claim_runs_apply_once_and_rejects_mismatched_payload(store):
    ev = event()
    barrier = Barrier(2)
    applied = []

    def worker():
        with Session(store) as db, db.begin():
            barrier.wait(timeout=5)
            def apply():
                applied.append(1)
                sleep(0.05)
            return consume.once(db, "test.consumer.v1", ev, apply)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(worker)
        f2 = pool.submit(worker)
        results = sorted([f1.result(timeout=10), f2.result(timeout=10)])

    assert results == [False, True]
    assert len(applied) == 1

    tampered = ev.model_copy(update={"data": {"to": "other@example.com"}})
    with Session(store) as db, db.begin():
        with pytest.raises(ValueError, match="different payload"):
            consume.once(db, "test.consumer.v1", tampered, lambda: pytest.fail("Should not run"))
