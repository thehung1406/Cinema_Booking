"""Transactional dirty revisions -> full replacement facts -> own public outbox.

Each runtime connects only to its own database. No timestamp/MAX(id) cursor is
used: dirty keys persist across outages and snapshots overlap versioned events.
"""

import argparse, hashlib, json, os, time
from datetime import timezone
from secrets import compare_digest
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL
from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, AwareDatetime
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from .events import EventEnvelope
from .outbox import enqueue, relay_one
from .broker import Publisher
from .logging import service_logger
from .reporting_v2 import seed_missing_keys

REPORT_INTERVAL_SECONDS = 10


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(pattern="^(booking|payment|catalog|cinema|review)$")
    generation: UUID
    kind: str = Field(pattern="^[a-z_]{1,30}$")
    key: str = Field(min_length=1, max_length=100)
    version: int = Field(gt=0)
    changed_at: AwareDatetime
    deleted: bool
    payload: dict


class Checkpoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str = Field(pattern="^(booking|payment|catalog|cinema|review)$")
    generation: UUID
    sha256: str = Field(pattern="^[a-f0-9]{64}$")
    count: int = Field(ge=0)
    as_of: AwareDatetime


class Heartbeat(Checkpoint):
    pass


def wire(source, generation, row):
    return Fact(source=source, generation=generation, **dict(row)).model_dump(
        mode="json"
    )


def digest_facts(rows):
    return hashlib.sha256(
        b"".join(
            (json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n").encode()
            for row in rows
        )
    ).hexdigest()


def checkpoint(engine, source):
    with Session(engine) as db, db.begin():
        # Materializers set this flag in the same transaction as their fact writes.
        # Locking the state here fences those commits across the digest read.
        row = (
            db.execute(
                text(
                    "SELECT generation, checkpoint FROM report_source_state "
                    "WHERE id=1 AND needs_checkpoint FOR UPDATE"
                )
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            return False
        # A later business write can commit during the scan. Sample the watermark
        # in the same statement that observes the source caught up.
        stamp = db.execute(text("""SELECT statement_timestamp()
                WHERE NOT EXISTS (SELECT 1 FROM report_dirty WHERE pending)
                  AND NOT EXISTS (
                    SELECT 1 FROM outbox_events
                    WHERE event_type='ReportFactChanged.v1' AND status<>'PUBLISHED'
                  )""")).scalar_one_or_none()
        if stamp is None:
            return False
        data = [
            wire(source, row["generation"], fact)
            for fact in db.execute(
                text("SELECT * FROM report_source_facts ORDER BY kind,key")
            ).mappings()
        ]
        version = row["checkpoint"] + 1
        count, sha256 = len(data), digest_facts(data)
        db.execute(
            text("""UPDATE report_source_state
                SET checkpoint=:version, last_checkpoint_count=:count,
                    last_checkpoint_sha256=:sha256, needs_checkpoint=false
                WHERE id=1"""),
            {"version": version, "count": count, "sha256": sha256},
        )
        enqueue(
            db,
            EventEnvelope(
                event_type="ReportCheckpoint.v1",
                producer="reporting-source:" + source,
                aggregate_id=source + ":checkpoint",
                aggregate_version=version,
                correlation_id="reporting:" + source,
                data=dict(
                    source=source,
                    generation=str(row["generation"]),
                    sha256=sha256,
                    count=count,
                    as_of=stamp.astimezone(timezone.utc).isoformat(),
                ),
            ),
            "public",
        )
        return True


def publish_heartbeat(engine, source, publish):
    with engine.connect() as conn:
        row = (
            conn.execute(
                text("""SELECT generation, checkpoint, last_checkpoint_count,
                              last_checkpoint_sha256, statement_timestamp() AS as_of
                    FROM report_source_state s
                    WHERE id=1 AND checkpoint>0 AND NOT needs_checkpoint
                      AND last_checkpoint_count IS NOT NULL
                      AND last_checkpoint_sha256 IS NOT NULL
                      AND NOT EXISTS (SELECT 1 FROM report_dirty WHERE pending)
                      AND NOT EXISTS (
                        SELECT 1 FROM outbox_events
                        WHERE event_type='ReportCheckpoint.v1' AND aggregate_id=:checkpoint_id
                          AND aggregate_version=s.checkpoint AND status<>'PUBLISHED'
                      )"""),
                {"checkpoint_id": source + ":checkpoint"},
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        return False
    publish(
        "public",
        EventEnvelope(
            event_type="ReportHeartbeat.v1",
            producer="reporting-source:" + source,
            aggregate_id=source + ":heartbeat",
            aggregate_version=row["checkpoint"],
            correlation_id="reporting:" + source,
            data=dict(
                source=source,
                generation=str(row["generation"]),
                sha256=row["last_checkpoint_sha256"],
                count=row["last_checkpoint_count"],
                as_of=row["as_of"].astimezone(timezone.utc).isoformat(),
            ),
        ),
    )
    return True


def materialize(engine, source, limit=500):
    """No locks on business rows. Per-key dirty row lock serializes only the feed.

    A concurrent business write either commits before this lock (included now),
    or increments the dirty revision after we commit (included next time).
    Intermediate revisions may coalesce: every event is a complete replacement.
    """
    with Session(engine) as db, db.begin():
        dirty = (
            db.execute(
                text(
                    """SELECT kind,key,version,changed_at FROM report_dirty
                    WHERE pending ORDER BY kind,key LIMIT :limit FOR UPDATE SKIP LOCKED"""
                ),
                {"limit": limit},
            )
            .mappings()
            .all()
        )
        if not dirty:
            return 0
        generation = db.execute(
            text("SELECT generation FROM report_source_state WHERE id=1")
        ).scalar_one()
        for item in dirty:
            payload = db.execute(
                text(
                    "SELECT payload FROM reporting_export WHERE kind=:kind AND key=:key"
                ),
                dict(item),
            ).scalar_one_or_none()
            values = {
                **dict(item),
                "deleted": payload is None,
                "payload": payload or {},
            }
            db.execute(
                text(
                    """INSERT INTO report_source_facts(kind,key,version,changed_at,deleted,payload)
                VALUES (:kind,:key,:version,:changed_at,:deleted,CAST(:body AS jsonb))
                ON CONFLICT(kind,key) DO UPDATE SET version=EXCLUDED.version,changed_at=EXCLUDED.changed_at,
                deleted=EXCLUDED.deleted,payload=EXCLUDED.payload"""
                ),
                {**values, "body": json.dumps(values["payload"])},
            )
            data = wire(source, generation, values)
            event = EventEnvelope(
                event_id=uuid5(
                    NAMESPACE_URL,
                    f'report:{generation}:{item["kind"]}:{item["key"]}:{item["version"]}',
                ),
                event_type="ReportFactChanged.v1",
                occurred_at=item["changed_at"],
                producer="reporting-source:" + source,
                aggregate_id=f'{source}:{item["kind"]}:{item["key"]}',
                aggregate_version=item["version"],
                correlation_id="reporting:" + source,
                data=data,
            )
            enqueue(db, event, "public")
        db.execute(
            text("UPDATE report_dirty SET pending=false WHERE kind=:kind AND key=:key"),
            [{"kind": item["kind"], "key": item["key"]} for item in dirty],
        )
        db.execute(
            text("UPDATE report_source_state SET needs_checkpoint=true WHERE id=1")
        )
        return len(dirty)


def snapshot(engine, source):
    # An explicit repair snapshot can recover rows imported with triggers disabled.
    with engine.begin() as conn:
        seed_missing_keys(conn)
    while materialize(engine, source):
        pass
    sid = uuid4()
    with engine.connect().execution_options(
        isolation_level="REPEATABLE READ"
    ) as conn, conn.begin():
        generation, stamp = conn.execute(
            text(
                "SELECT generation, statement_timestamp() FROM report_source_state WHERE id=1"
            )
        ).one()
        rows = (
            conn.execute(text("SELECT * FROM report_source_facts ORDER BY kind,key"))
            .mappings()
            .all()
        )
        data = [wire(source, generation, row) for row in rows]
        digest = digest_facts(data)
        conn.execute(
            text(
                "INSERT INTO report_snapshots VALUES (:id,:generation,:stamp,:count,:sha)"
            ),
            dict(
                id=sid, generation=generation, stamp=stamp, count=len(data), sha=digest
            ),
        )
        for start in range(0, len(data), 500):
            conn.execute(
                text(
                    "INSERT INTO report_snapshot_rows VALUES (:id,:ordinal,CAST(:fact AS jsonb))"
                ),
                [
                    dict(id=sid, ordinal=i, fact=json.dumps(data[i]))
                    for i in range(start, min(start + 500, len(data)))
                ],
            )
    return dict(
        snapshot_id=str(sid),
        source=source,
        generation=str(generation),
        as_of=stamp.astimezone(timezone.utc).isoformat(),
        count=len(data),
        sha256=digest,
    )


def source_router(engine, key, source):
    def private(x_service_key: str = Header(default="")):
        if len(key) < 32:
            raise HTTPException(503, "Reporting export credential missing")
        if not compare_digest(key.encode(), x_service_key.encode()):
            raise HTTPException(401, "Invalid service credential")

    from fastapi import Depends

    router = APIRouter(
        prefix="/internal/v1/reporting",
        dependencies=[Depends(private)],
        include_in_schema=False,
    )

    @router.post("/snapshots")
    def create():
        return snapshot(engine, source)

    @router.get("/snapshots/{snapshot_id}")
    def page(
        snapshot_id: UUID,
        after: int = Query(-1, ge=-1),
        limit: int = Query(250, ge=1, le=500),
    ):
        with engine.connect() as conn:
            page_rows = (
                conn.execute(
                    text("""SELECT page.ordinal, page.fact FROM report_snapshots s
                        LEFT JOIN LATERAL (
                          SELECT ordinal,fact FROM report_snapshot_rows
                          WHERE snapshot_id=s.id AND ordinal>:after
                          ORDER BY ordinal LIMIT :limit
                        ) page ON true
                        WHERE s.id=:id ORDER BY page.ordinal"""),
                    dict(id=snapshot_id, after=after, limit=limit),
                )
                .mappings()
                .all()
            )
            if not page_rows:
                raise HTTPException(404, "Snapshot not found")
            rows = [row for row in page_rows if row["ordinal"] is not None]
            return dict(
                items=[r["fact"] for r in rows],
                next_cursor=rows[-1]["ordinal"] if rows else after,
            )

    @router.get("/state")
    def state():
        with engine.connect() as conn:
            generation, pending = conn.execute(
                text(
                    """SELECT generation, (SELECT count(*) FROM report_dirty WHERE pending)
                    FROM report_source_state WHERE id=1"""
                )
            ).one()
            return dict(generation=str(generation), pending=pending)

    return router


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--source",
        required=True,
        choices=["booking", "payment", "catalog", "cinema", "review"],
    )
    args = parser.parse_args()
    engine = create_engine(os.environ["REPORT_SOURCE_DATABASE_URL"], pool_pre_ping=True)
    publisher = Publisher(
        os.environ["REPORT_SOURCE_AMQP_URL"], os.environ["REPORT_SOURCE_AMQP_URL"]
    )
    log = service_logger("report-source-" + args.source)
    next_report = time.monotonic()
    try:
        while True:
            try:
                publisher.service_connections()
                materialize(engine, args.source)
                for _ in range(100):
                    publisher.service_connections()
                    if not relay_one(
                        engine,
                        publisher,
                        event_types=["ReportFactChanged.v1", "ReportCheckpoint.v1"],
                    ):
                        break
                now = time.monotonic()
                if now >= next_report:
                    next_report = now + REPORT_INTERVAL_SECONDS
                    if not checkpoint(engine, args.source):
                        publish_heartbeat(engine, args.source, publisher)
            except Exception as exc:
                publisher.close()
                log.warning("capture deferred type=%s", type(exc).__name__)
            time.sleep(1)
    finally:
        publisher.close()


if __name__ == "__main__":
    main()
