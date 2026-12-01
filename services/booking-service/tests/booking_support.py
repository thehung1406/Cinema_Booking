import os
import re
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4
import pytest
import redis as redis_lib
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, text
from sqlmodel import Session


@pytest.fixture
def booking_store(monkeypatch, request):
    url = os.environ.get("BOOKING_DATABASE_URL", "")
    redis_url = os.environ.get("BOOKING_REDIS_URL", "")
    if "test" not in url:
        pytest.skip("Isolated Booking PostgreSQL required")
    if "test" not in redis_url:
        pytest.skip("Isolated Booking Redis required")
    from booking_service import reservations
    from booking_service.config import settings

    rclient = redis_lib.Redis.from_url(redis_url, decode_responses=True, socket_timeout=3)
    rclient.flushdb()
    monkeypatch.setenv("BOOKING_REDIS_URL", redis_url)
    monkeypatch.setattr(settings, "redis_url", redis_url)
    reservations._REDIS_CLIENTS.clear()

    root = create_engine(url)
    schema = "booking_test_" + uuid4().hex
    with root.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema},public"})
    from sqlalchemy.engine import make_url
    migration_url = make_url(url).update_query_dict({"options": f"-csearch_path={schema},public"})
    monkeypatch.setenv("BOOKING_DATABASE_URL", migration_url.render_as_string(hide_password=False))
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    try:
        command.upgrade(config, getattr(request, "param", "head"))
        yield engine
    finally:
        rclient.flushdb()
        rclient.close()
        reservations._REDIS_CLIENTS.clear()
        engine.dispose()
        with root.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        root.dispose()


def _start_lock_transaction(db):
    db.execute(text("SET LOCAL lock_timeout = '15s'"))
    db.execute(text("SET LOCAL statement_timeout = '20s'"))
    return db.scalar(text("SELECT pg_backend_pid()"))


def run_during_expiry(engine, showtime_id, operation):
    """Run an operation that owns its commit or rollback while expiry holds the showtime advisory lock."""
    from booking_service import reservations, sales

    worker_pid = Future()
    lock_statements = []

    def record_lock(conn, cursor, statement, parameters, context, executemany):
        sql = " ".join(statement.lower().split())
        if re.search(r"\bfor (?:update|no key update|share|key share)\b", sql):
            relation = re.search(r"\bfrom (?:\w+\.)?(\w+)\b", sql)
            lock_statements.append((relation[1] if relation else None, sql))

    def run_operation():
        with engine.connect() as connection, Session(connection) as db:
            event.listen(connection, "before_cursor_execute", record_lock)
            try:
                worker_pid.set_result(_start_lock_transaction(db))
                return operation(db)
            finally:
                event.remove(connection, "before_cursor_execute", record_lock)

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as expiry_db:
        with expiry_db.begin():
            expiry_pid = _start_lock_transaction(expiry_db)
            sales.lock_showtime(expiry_db, showtime_id)
            worker = pool.submit(run_operation)
            blocked_by_expiry = text("SELECT :expiry_pid = ANY(pg_blocking_pids(:worker_pid))")
            deadline = monotonic() + 10
            while monotonic() < deadline:
                if worker.done():
                    worker.result()
                    pytest.fail(f"Operation finished without waiting for the showtime lock: {lock_statements}")
                if worker_pid.done() and expiry_db.scalar(
                    blocked_by_expiry, {"expiry_pid": expiry_pid, "worker_pid": worker_pid.result()}
                ):
                    break
                sleep(0.01)
            else:
                pytest.fail(f"Operation did not wait for expiry's showtime lock: {lock_statements}")

            assert lock_statements == [], lock_statements
            expired_count = reservations.expire_show(expiry_db, showtime_id)
        result = worker.result(timeout=20)

    assert [table for table, _ in lock_statements] == ["bookings"], lock_statements
    assert all(re.search(r"\bfor update\b", sql) for _, sql in lock_statements), lock_statements
    return expired_count, result
