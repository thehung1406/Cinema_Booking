"""On-demand retention for a single Reporting or source owner database."""

import argparse
import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from .events import utcnow


@dataclass(frozen=True)
class RetentionTable:
    name: str
    timestamp: str
    key: tuple[str, ...]
    batch_size: int = 500
    scope: str | None = None

    @property
    def predicate(self) -> str:
        cutoff = f"{self.timestamp} < :cutoff"
        return f"{cutoff} AND {self.scope}" if self.scope else cutoff


OUTBOX = RetentionTable(
    "outbox_events",
    "published_at",
    ("event_id",),
    scope="""status = 'PUBLISHED' AND destination = 'public'
             AND event_type IN ('ReportFactChanged.v1', 'ReportCheckpoint.v1')""",
)
SNAPSHOTS = RetentionTable("report_snapshots", "created_at", ("id",), batch_size=1)
INBOX = RetentionTable(
    "inbox_events",
    "processed_at",
    ("consumer", "event_id"),
    scope="consumer = 'reporting.facts.v1'",
)


def count_eligible(engine: Engine, cutoffs: dict[RetentionTable, datetime]) -> dict:
    with engine.connect().execution_options(
        isolation_level="REPEATABLE READ", postgresql_readonly=True
    ) as conn, conn.begin():
        return {
            table.name: {
                "cutoff": cutoff.isoformat(),
                "eligible": conn.execute(
                    text(f"SELECT count(*) FROM {table.name} WHERE {table.predicate}"),
                    {"cutoff": cutoff},
                ).scalar_one(),
            }
            for table, cutoff in cutoffs.items()
        }


def delete_expired(engine: Engine, table: RetentionTable, cutoff: datetime) -> int:
    # Table definitions are fixed above. The cutoff and batch size are bound values.
    keys = ", ".join(table.key)
    match = " AND ".join(f"target.{key} = batch.{key}" for key in table.key)
    statement = text(f"""
        WITH candidates AS (
            SELECT {keys} FROM {table.name} WHERE {table.predicate}
            ORDER BY {table.timestamp}, {keys}
            LIMIT :batch_size FOR UPDATE SKIP LOCKED
        ), deleted AS (
            DELETE FROM {table.name} AS target USING candidates AS batch
            WHERE {match} RETURNING 1
        )
        SELECT count(*) FROM deleted
        """)
    total = 0
    while True:
        with engine.begin() as conn:
            deleted = conn.execute(
                statement, {"cutoff": cutoff, "batch_size": table.batch_size}
            ).scalar_one()
        if not deleted:
            return total
        total += deleted


def positive_days(value: str) -> int:
    try:
        days = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(
            "expected a positive number of whole days"
        ) from None
    if days <= 0:
        raise argparse.ArgumentTypeError("expected a positive number of whole days")
    return days


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    targets = parser.add_subparsers(dest="target", required=True)
    source = targets.add_parser("source", help="one Reporting source database")
    source.add_argument("--outbox-days", required=True, type=positive_days)
    source.add_argument("--snapshot-days", required=True, type=positive_days)
    source.set_defaults(database_var="REPORT_SOURCE_DATABASE_URL")
    reporting = targets.add_parser("reporting", help="the Reporting database")
    reporting.add_argument("--inbox-days", required=True, type=positive_days)
    reporting.set_defaults(database_var="REPORTING_DATABASE_URL")
    for target in (source, reporting):
        target.add_argument("--apply", action="store_true", help="delete eligible rows")
    args = parser.parse_args(argv)

    now = utcnow()
    try:
        if args.target == "source":
            cutoffs = {
                OUTBOX: now - timedelta(days=args.outbox_days),
                SNAPSHOTS: now - timedelta(days=args.snapshot_days),
            }
        else:
            cutoffs = {INBOX: now - timedelta(days=args.inbox_days)}
    except OverflowError:
        parser.error("retention days exceed the supported timestamp range")

    database_url = os.environ.get(args.database_var)
    if not database_url:
        parser.exit(1, f"{args.database_var} is required.\n")
    try:
        engine = create_engine(database_url, pool_pre_ping=True)
        try:
            if args.apply:
                tables = {
                    table.name: {
                        "cutoff": cutoff.isoformat(),
                        "deleted": delete_expired(engine, table, cutoff),
                    }
                    for table, cutoff in cutoffs.items()
                }
            else:
                tables = count_eligible(engine, cutoffs)
        finally:
            engine.dispose()
    except (SQLAlchemyError, ValueError, ImportError) as exc:
        parser.exit(1, f"Retention failed ({type(exc).__name__}).\n")

    print(
        json.dumps(
            {
                "target": args.target,
                "mode": "apply" if args.apply else "dry-run",
                "tables": tables,
            }
        )
    )


if __name__ == "__main__":
    main()
