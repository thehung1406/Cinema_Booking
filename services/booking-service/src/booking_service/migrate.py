"""Privileged one-shot copy/verify, never used by the runtime API.

Copies allowlisted transaction/projection/messaging tables. Refuses to overwrite divergent data.
"""

import argparse
from datetime import date, datetime, time, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy import MetaData, Table, create_engine, func, inspect, select, text
from sqlalchemy.engine import make_url

from .config import Settings
from .models import Model, SalesBase
from cinema_platform.events import MessagingBase
from cinema_platform.reporting_v2 import seed_missing_keys

TABLE_MAP = {**Model.metadata.tables, **SalesBase.metadata.tables, **MessagingBase.metadata.tables}

TABLES = (
    "booking_sales_configurations",
    "bookings",
    "booking_details",
    "booking_food_items",
    "payments",
    "tickets",
    "seat_status",
    "outbox_events",
    "inbox_events",
    "message_replay_audits",
)
TARGET_TABLES = tuple(name for name in TABLES if name != "booking_details")
TICKET_FACT_COLUMNS = ("booking_id", "seat_id", "price", "ticket_code", "status", "issued_at", "used_at")


def canonical(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, (UUID, date, time, Decimal)):
        return str(value)
    raise TypeError(type(value).__name__)


def _source_tickets(connection, tables):
    if "booking_details" not in tables:
        table = tables["tickets"]
        cols = [table.c[c] for c in ("id", *TICKET_FACT_COLUMNS)]
        rows = connection.execute(select(*cols).order_by(table.c.booking_id, table.c.seat_id)).mappings().all()
        return [dict(r) for r in rows]
    details, bookings, tickets = tables["booking_details"], tables["bookings"], tables["tickets"]
    query = (
        select(
            tickets.c.id.label("id"),
            details.c.booking_id.label("booking_id"),
            details.c.seat_id.label("seat_id"),
            details.c.price.label("price"),
            tickets.c.ticket_code.label("ticket_code"),
            tickets.c.status.label("ticket_status"),
            bookings.c.booking_status.label("booking_status"),
            tickets.c.issued_at.label("issued_at"),
            tickets.c.used_at.label("used_at"),
        )
        .select_from(
            details.join(bookings, bookings.c.id == details.c.booking_id).outerjoin(
                tickets, tickets.c.booking_detail_id == details.c.id
            )
        )
        .order_by(details.c.booking_id, details.c.seat_id)
    )
    merged = []
    for row in connection.execute(query).mappings():
        status = (
            row["ticket_status"]
            if row["id"] is not None
            else ("PENDING" if row["booking_status"] == "PENDING" else "CANCELLED")
        )
        merged.append(
            dict(
                id=row["id"],
                booking_id=row["booking_id"],
                seat_id=row["seat_id"],
                price=row["price"],
                ticket_code=row["ticket_code"],
                status=status,
                issued_at=row["issued_at"],
                used_at=row["used_at"],
            )
        )
    return merged


def snapshot(connection, tables, columns):
    summary = {}
    for name in TARGET_TABLES:
        digest, count = hashlib.sha256(), 0
        if name == "tickets":
            for row in _source_tickets(connection, tables):
                fact = {c: row[c] for c in TICKET_FACT_COLUMNS}
                digest.update(
                    json.dumps(fact, sort_keys=True, ensure_ascii=False, default=canonical, separators=(",", ":")).encode()
                    + b"\n"
                )
                count += 1
        else:
            table = tables[name]
            rows = (
                connection.execution_options(stream_results=True)
                .execute(select(*(table.c[c] for c in columns[name])).order_by(*table.primary_key.columns))
                .mappings()
            )
            for row in rows:
                item = dict(row)
                if name == "seat_status" and item.get("status") == "HOLD":
                    item["status"] = "AVAILABLE"
                digest.update(
                    json.dumps(
                        item, sort_keys=True, ensure_ascii=False, default=canonical, separators=(",", ":")
                    ).encode()
                    + b"\n"
                )
                count += 1
            rows.close()
            connection.execution_options(stream_results=False)
        summary[name] = {"rows": count, "sha256": digest.hexdigest()}
    return summary


def sequence_value(connection, name):
    return (
        connection.execute(
            text(
                """SELECT last_value FROM pg_sequences
        WHERE schemaname=current_schema()
        AND sequencename=split_part(pg_get_serial_sequence(:name, 'id'), '.', 2)"""
            ),
            {"name": name},
        ).scalar_one_or_none()
        or 0
    )


def reseed(source, destination):
    for name in ("bookings", "booking_food_items", "payments", "tickets", "seat_status"):
        src_max = source.execute(select(func.max(TABLE_MAP[name].c.id))).scalar_one() or 0
        dst_max = destination.execute(select(func.max(TABLE_MAP[name].c.id))).scalar_one() or 0
        maximum = max(src_max, dst_max, sequence_value(source, name), sequence_value(destination, name))
        destination.execute(
            text("SELECT setval(pg_get_serial_sequence(:name, 'id'), :value, :called)"),
            {"name": name, "value": max(maximum, 1), "called": maximum > 0},
        )


def bootstrap(db):
    from .models import Booking, SalesConfiguration, SeatStatus, Ticket
    from .checkout import create_checkout
    from sqlmodel import select

    confirmed_seats = set()
    for booking in db.exec(select(Booking).order_by(Booking.id)):
        if not db.get(SalesConfiguration, (booking.showtime_id, booking.sales_version)):
            raise ValueError("Missing sales history")
        details = list(db.exec(select(Ticket).where(Ticket.booking_id == booking.id).order_by(Ticket.seat_id)))
        create_checkout(db, booking)
        if booking.booking_status == "CONFIRMED":
            for detail in details:
                key = (booking.showtime_id, detail.seat_id)
                seat = db.exec(
                    select(SeatStatus).where(
                        SeatStatus.showtime_id == booking.showtime_id,
                        SeatStatus.seat_id == detail.seat_id,
                        SeatStatus.status == "BOOKED",
                    )
                ).first()
                if seat is None or key in confirmed_seats:
                    raise ValueError("Ambiguous booked-seat ownership")
                confirmed_seats.add(key)
    db.flush()
    for seat in db.exec(select(SeatStatus).where(SeatStatus.status == "BOOKED")):
        if (seat.showtime_id, seat.seat_id) not in confirmed_seats:
            raise ValueError("Booked seat has no confirmed order")


def transfer(source, target, *, apply=False, frozen=False):
    if apply and not frozen:
        raise ValueError("Freeze Booking source and target writers before copy")
    if source.url == target.url:
        raise ValueError("Separate databases required")
    src_inspector = inspect(source)
    source_tables = TABLES if src_inspector.has_table("booking_details") else TARGET_TABLES
    has_gates = src_inspector.has_table("booking_sales_gates")
    reflected = {name: Table(name, MetaData(), autoload_with=source) for name in source_tables}
    if has_gates:
        gates_table = Table("booking_sales_gates", MetaData(), autoload_with=source)
    columns = {
        name: [c for c in reflected[name].c.keys() if c in TABLE_MAP[name].c]
        for name in TARGET_TABLES
        if name != "tickets"
    }
    with source.connect().execution_options(isolation_level="REPEATABLE READ") as src, src.begin():
        src.execute(text("SET TRANSACTION READ ONLY"))
        if apply:
            if (
                src.execute(text("SELECT owner FROM domain_ownership WHERE domain='booking'")).scalar_one()
                != "maintenance"
            ):
                raise ValueError("Source is not fenced")
            if "hold_expired_at" in reflected["seat_status"].c and src.execute(
                text("SELECT count(*) FROM seat_status WHERE status='HOLD' AND hold_expired_at>CURRENT_TIMESTAMP")
            ).scalar_one():
                raise ValueError("Wait for live holds")
            if src.execute(
                text(
                    "SELECT count(*) FROM bookings WHERE booking_status='PENDING'"
                    " AND COALESCE(expires_at,booking_date+interval '10 minutes')>CURRENT_TIMESTAMP"
                )
            ).scalar_one():
                raise ValueError("Wait for pending checkout")
        if apply and src.execute(text("SELECT count(*) FROM bookings WHERE booking_status='PENDING'")).scalar_one():
            raise ValueError("Run legacy expiry cleanup and drain all pending orders before freeze")
        before = snapshot(src, reflected, columns)
        with target.begin() as dst:
            dst.execute(text("SELECT pg_advisory_xact_lock(78433268)"))
            current = snapshot(dst, TABLE_MAP, columns)
            if current == before:
                if apply:
                    reseed(src, dst)
                return dict(verified=True, copied=False, tables=before)
            if not apply:
                raise ValueError("Booking source/target checksums differ")
            if any(item["rows"] for item in current.values()) or dst.execute(
                text("SELECT count(*) FROM checkout_snapshots")
            ).scalar_one():
                raise ValueError("Nonempty destination differs; refusing overwrite")
            for name in TARGET_TABLES:
                dst.execute(text(f"ALTER TABLE {name} DISABLE TRIGGER USER"))
            gate_by_show = {}
            if has_gates:
                for g in src.execute(select(gates_table)).mappings():
                    gate_by_show[g["showtime_id"]] = dict(g)
            for name in TARGET_TABLES:
                if name == "tickets":
                    ticket_rows = _source_tickets(src, reflected)
                    next_id = max((r["id"] for r in ticket_rows if r["id"] is not None), default=0)
                    for row in ticket_rows:
                        if row["id"] is None:
                            next_id += 1
                            row["id"] = next_id
                    if ticket_rows:
                        dst.execute(TABLE_MAP["tickets"].insert(), ticket_rows)
                    continue
                cols = columns[name]
                rows = (
                    src.execution_options(stream_results=True)
                    .execute(select(*(reflected[name].c[c] for c in cols)).order_by(*reflected[name].primary_key.columns))
                    .mappings()
                )
                while batch := rows.fetchmany(500):
                    payload = [dict(r) for r in batch]
                    if name == "seat_status":
                        for item in payload:
                            if item.get("status") == "HOLD":
                                item["status"] = "AVAILABLE"
                    if name == "booking_sales_configurations" and has_gates:
                        for item in payload:
                            gate_row = gate_by_show.get(item["showtime_id"])
                            if gate_row and gate_row["sales_version"] == item["sales_version"]:
                                item.update(
                                    is_current=True,
                                    is_open=gate_row["is_open"],
                                    epoch=gate_row["epoch"],
                                    action=gate_row["action"],
                                )
                            else:
                                item.update(
                                    is_current=False,
                                    is_open=False,
                                    epoch=0,
                                    action="IMPORT",
                                )
                    dst.execute(TABLE_MAP[name].insert(), payload)
                rows.close()
                src.execution_options(stream_results=False)
            if snapshot(dst, TABLE_MAP, columns) != before:
                raise ValueError("Post-copy original-column checksum mismatch")
            from sqlmodel import Session

            with Session(bind=dst, join_transaction_mode="create_savepoint") as db:
                bootstrap(db)
                db.commit()
            if snapshot(dst, TABLE_MAP, columns) != before:
                raise ValueError("Bootstrap changed original financial/history facts")
            for name in TARGET_TABLES:
                dst.execute(text(f"ALTER TABLE {name} ENABLE TRIGGER USER"))
            seed_missing_keys(dst)
            reseed(src, dst)
    return dict(verified=True, copied=True, tables=before)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--source-host", default="postgres")
    parser.add_argument("--source-port", type=int, default=5432)
    parser.add_argument("--source-origin", default="http://fastapi:8000")
    parser.add_argument("--destination-origin", default="http://booking-service:8087")
    parser.add_argument("--manifest", default="/tmp/booking-copy-manifest.json")
    args = parser.parse_args()
    settings = Settings()
    with httpx.Client(timeout=5, trust_env=False) as http:
        headers = {"X-Service-Key": settings.service_key}
        src_state = http.get(args.source_origin + "/internal/v1/booking-read/ownership", headers=headers)
        dst_state = http.get(args.destination_origin + "/internal/v1/migration/state", headers=headers)
        src_state.raise_for_status()
        dst_state.raise_for_status()
        frozen = src_state.json()["owner"] == "maintenance" and not dst_state.json()["writes_enabled"]
    source = create_engine(make_url(os.environ["DATABASE_URL"]).set(host=args.source_host, port=args.source_port))
    result = transfer(source, create_engine(settings.database_url), apply=args.apply, frozen=frozen)
    Path(args.manifest).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            dict(
                verified=result["verified"],
                copied=result["copied"],
                rows={name: row["rows"] for name, row in result["tables"].items()},
            )
        )
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            "Booking migration failed; type="
            + type(exc).__name__
            + ("; " + str(exc)[:200] if isinstance(exc, ValueError) else "")
        )
        raise SystemExit(1)
