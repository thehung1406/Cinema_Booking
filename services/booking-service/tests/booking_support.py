import os
import re
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, event, text
from sqlmodel import Session


@pytest.fixture
def booking_store(monkeypatch, request):
    url=os.environ.get("BOOKING_DATABASE_URL", "")
    if "test" not in url: pytest.skip("Isolated Booking PostgreSQL required")
    root=create_engine(url)
    schema="booking_test_"+uuid4().hex
    with root.begin() as conn: conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine=create_engine(url,connect_args={"options":f"-csearch_path={schema},public"})
    # Run the actual frozen migration, including capacity, overlap and immutability guards.
    from sqlalchemy.engine import make_url
    migration_url=make_url(url).update_query_dict({"options":f"-csearch_path={schema},public"})
    monkeypatch.setenv("BOOKING_DATABASE_URL",migration_url.render_as_string(hide_password=False))
    config=Config(str(Path(__file__).resolve().parents[1]/"alembic.ini"))
    try:
        command.upgrade(config, getattr(request, "param", "head"))
        yield engine
    finally:
        engine.dispose()
        with root.begin() as conn: conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        root.dispose()


def _start_lock_transaction(db):
    db.execute(text("SET LOCAL lock_timeout = '15s'"))
    db.execute(text("SET LOCAL statement_timeout = '20s'"))
    return db.scalar(text("SELECT pg_backend_pid()"))


def run_during_expiry(engine, showtime_id, operation, *, locks_seats=True):
    """Run an operation that owns its commit or rollback while expiry holds the gate."""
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

    # Close or roll back the expiry transaction before the executor joins the worker.
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as expiry_db:
        with expiry_db.begin():
            expiry_pid = _start_lock_transaction(expiry_db)
            sales.gate(expiry_db, showtime_id, lock=True)
            worker = pool.submit(run_operation)
            blocked_by_expiry = text("SELECT :expiry_pid = ANY(pg_blocking_pids(:worker_pid))")
            deadline = monotonic() + 10
            while monotonic() < deadline:
                if worker.done():
                    worker.result()
                    pytest.fail(f"Operation finished without waiting for the sales gate: {lock_statements}")
                if worker_pid.done() and expiry_db.scalar(
                    blocked_by_expiry, {"expiry_pid": expiry_pid, "worker_pid": worker_pid.result()}
                ):
                    break
                sleep(0.01)
            else:
                pytest.fail(f"Operation did not wait for expiry's sales gate: {lock_statements}")

            assert [table for table, _ in lock_statements] == ["booking_sales_gates"], lock_statements
            assert re.search(r"\bfor update\b", lock_statements[0][1]), lock_statements
            expired_count = reservations.expire_show(expiry_db, showtime_id)
        result = worker.result(timeout=20)

    expected_order = ["booking_sales_gates", "reservations", "bookings"]
    if locks_seats:
        expected_order.append("seat_status")
    assert [table for table, _ in lock_statements] == expected_order, lock_statements
    assert all(re.search(r"\bfor update\b", sql) for _, sql in lock_statements), lock_statements
    if locks_seats:
        seat_sql = lock_statements[-1][1]
        assert re.search(r"\border by seat_status\.seat_id(?: asc)? for update\b", seat_sql), seat_sql
    return expired_count, result
