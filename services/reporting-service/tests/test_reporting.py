from datetime import datetime, timezone, date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
import hashlib, json, os, time
import httpx, pika, pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text, event
from sqlalchemy.orm import Session
from psycopg2.extensions import cursor
from cinema_platform.reporting import (
    Fact,
    materialize,
    snapshot,
    source_router,
    checkpoint,
    digest_facts,
)
from cinema_platform.events import EventEnvelope, OutboxRecord, InboxRecord
from cinema_platform.broker import Publisher, connect
from cinema_platform.consume import RetryableEventError
from cinema_platform.outbox import enqueue
from reporting_service.models import Projection, SourceState
from reporting_service.projection import apply, receive, source_digest
from reporting_service.config import Settings, SOURCES
from reporting_service.main import create_app, Filters
from reporting_service.reports import report
from reporting_service.bootstrap import bootstrap
from test_saga import new_order, capture, deliver
from booking_service import facts as booking_facts
from booking_service.models import Booking

KEY = "isolated-reporting-service-key-32-characters-test-only"
AI_KEY = "isolated-ai-service-key-32-characters-test-only"


def seed(db):
    generations = {s: uuid4() for s in SOURCES}
    stamp = datetime.now(timezone.utc)

    def put(source, kind, key, payload):
        apply(
            db,
            Fact(
                source=source,
                generation=generations[source],
                kind=kind,
                key=str(key),
                version=1,
                changed_at=stamp,
                deleted=False,
                payload=payload,
            ),
        )

    put("catalog", "film", 1, dict(id=1, title="=Safe film", retired=False))
    for version, seats, current in [(1, [1, 2, 3], False), (2, [1, 2], True)]:
        put(
            "booking",
            "config",
            f"10:{version}",
            dict(
                showtime_id=10,
                sales_version=version,
                is_current=current,
                film_id=1,
                theater_id=2,
                show_date="2026-11-02",
                status="ACTIVE",
                active_seat_ids=seats,
            ),
        )
    put("booking", "booked_seats", 10, dict(showtime_id=10, seat_ids=[1, 3]))
    put(
        "booking",
        "booking",
        1,
        dict(
            id=1,
            showtime_id=10,
            sales_version=1,
            total_amount="185000.00",
            booking_status="CONFIRMED",
            payment_status="PAID",
            accepted_payment_id=1,
            accepted_checkout_version=1,
            seats=[
                dict(seat_id=1, valid_ticket=True),
                dict(seat_id=3, valid_ticket=True),
            ],
        ),
    )
    for pid in [1, 2]:
        put(
            "payment",
            "payment",
            pid,
            dict(
                id=pid,
                booking_id=1,
                checkout_version=1,
                amount="185000.00",
                currency="VND",
                status="PAID",
            ),
        )
    for rid, version, label, status, updated in [
        (1, 1, "positive", "succeeded", "2026-11-01T17:00:00+00:00"),
        (2, 0, "negative", "succeeded", "2026-11-02T16:59:59+00:00"),
        (3, 1, "neutral", "succeeded", "2026-11-02T17:00:00+00:00"),
    ]:
        put(
            "review",
            "review",
            rid,
            dict(
                id=rid,
                film_id=1,
                updated_at=updated,
                content_version=1,
                is_deleted=False,
                moderation_status="approved",
                sentiment_version=version,
                sentiment_status=status,
                label=label,
                model_version="test",
            ),
        )
    for source in SOURCES:
        state = db.get(SourceState, source)
        if state is None:
            state = SourceState(source=source, generation=str(generations[source]))
            db.add(state)
        state.bootstrapped = True
        state.snapshot_at = stamp
        state.verified_at = stamp
    db.commit()
    return generations


def test_report_semantics_food_total_not_attempts_active_slots_and_vietnam_review_window(
    reporting_store, monkeypatch
):
    import reporting_service.reports as reports

    monkeypatch.setattr(
        reports, "now", lambda: datetime(2026, 11, 3, tzinfo=timezone.utc)
    )
    with Session(reporting_store) as db:
        seed(db)
        result = report(
            db, Filters(start_date=date(2026, 11, 2), end_date=date(2026, 11, 2))
        )
        assert (
            result["revenue"] == 185000
            and result["booking_count"] == 1
            and result["ticket_count"] == 2
        )
        assert (
            result["seat_slots"] == 2
            and result["occupied_seats"] == 1
            and result["occupancy"] == 50
        )
        assert result["sentiments"] == dict(
            positive=1, neutral=0, negative=0, total=2, pending=1, coverage=50.0
        )
        assert (
            report(
                db,
                Filters(
                    start_date=date(2026, 11, 2),
                    end_date=date(2026, 11, 2),
                    theater_id=99,
                ),
            )["sentiments"]["total"]
            == 0
        )


def test_revisions_tombstones_conflicts_generation_and_inbox_commit(reporting_store):
    stamp = datetime.now(timezone.utc)
    gen = uuid4()

    def fact(version, deleted=False):
        return Fact(
            source="catalog",
            generation=gen,
            kind="film",
            key="1",
            version=version,
            changed_at=stamp,
            deleted=deleted,
            payload={} if deleted else dict(id=1, title=str(version)),
        )

    def envelope(value):
        return EventEnvelope(
            event_type="ReportFactChanged.v1",
            producer="reporting-source:catalog",
            aggregate_id="catalog:film:1",
            aggregate_version=value.version,
            data=value.model_dump(mode="json"),
            correlation_id="test",
        )

    event = envelope(fact(2))
    with Session(reporting_store) as db, db.begin():
        assert receive(db, event)
    with Session(reporting_store) as db, db.begin():
        assert receive(db, event) is False
        assert apply(db, fact(1)) == "old"
    with pytest.raises(ValueError):
        with Session(reporting_store) as db, db.begin():
            apply(
                db, fact(2).model_copy(update={"payload": dict(id=1, title="conflict")})
            )
    with Session(reporting_store) as db, db.begin():
        apply(db, fact(4, True))
        assert apply(db, fact(3)) == "old"
    with pytest.raises(ValueError):
        with Session(reporting_store) as db, db.begin():
            apply(db, fact(5).model_copy(update={"generation": uuid4()}))
    with Session(reporting_store) as db:
        assert db.get(Projection, ("catalog", "film", "1")).deleted


def test_real_source_snapshot_overlap_stream_and_historical_report_equivalence(
    pair, reporting_store
):
    bid = new_order(pair)
    capture(pair, bid)
    deliver(pair)
    # API snapshots use real source views and frozen capture triggers, no foreign DB in Reporting.
    cfg = Settings(service_key=KEY)
    clients = {"booking": pair.bc, "payment": pair.pc}

    def transport(req):
        source = next(
            k
            for k, v in cfg.source_origins.items()
            if req.url.host == httpx.URL(v).host
        )
        response = clients[source].request(
            req.method, req.url.raw_path.decode(), headers={"X-Service-Key": KEY}
        )
        return httpx.Response(response.status_code, json=response.json())

    assert pair.bc.post("/internal/v1/reporting/snapshots", headers={"X-Service-Key": AI_KEY}).status_code == 403
    with httpx.Client(transport=httpx.MockTransport(transport)) as http:
        for source in ["booking", "payment"]:
            assert bootstrap(reporting_store, cfg, source, http)["verified"]
    # A queued event older/equal to snapshot cannot double count or overwrite it.
    for engine in [pair.book, pair.pay]:
        with Session(engine) as db:
            events = [
                EventEnvelope.model_validate(o.payload)
                for o in db.scalars(
                    select(OutboxRecord).where(
                        OutboxRecord.event_type == "ReportFactChanged.v1"
                    )
                )
            ]
        for value in reversed(events):
            with Session(reporting_store) as db, db.begin():
                receive(db, value)
    with Session(pair.book) as db:
        old = booking_facts.report(db, date.today(), date.today() + timedelta(days=10))
    with Session(reporting_store) as db:
        for source in ["catalog", "review", "cinema"]:
            db.add(
                SourceState(
                    source=source,
                    generation=str(uuid4()),
                    bootstrapped=True,
                    snapshot_at=datetime.now(timezone.utc),
                )
            )
        film_id = old["by_film"][0]["film_id"]
        gen = db.get(SourceState, "catalog").generation
        apply(
            db,
            Fact(
                source="catalog",
                generation=gen,
                kind="film",
                key=str(film_id),
                version=1,
                changed_at=datetime.now(timezone.utc),
                deleted=False,
                payload=dict(id=film_id, title="Independent film"),
            ),
        )
        db.commit()
        result = report(
            db,
            Filters(
                start_date=date.today(), end_date=date.today() + timedelta(days=10)
            ),
        )
        for key in [
            "revenue",
            "booking_count",
            "ticket_count",
            "seat_slots",
            "occupied_seats",
            "occupancy",
        ]:
            assert result[key] == old[key], key
    # A rollback changes neither the domain fact nor its dirty revision.
    with pair.book.connect() as conn:
        before = conn.execute(
            text("SELECT version FROM report_dirty WHERE kind='booking' AND key=:id"),
            {"id": str(bid)},
        ).scalar_one()
    with Session(pair.book) as db:
        db.get(Booking, bid).payment_status = "FAILED"
        db.flush()
        db.rollback()
    with pair.book.connect() as conn:
        assert (
            conn.execute(
                text(
                    "SELECT version FROM report_dirty WHERE kind='booking' AND key=:id"
                ),
                {"id": str(bid)},
            ).scalar_one()
            == before
        )


@pytest.mark.parametrize("booking_store", ["booking_004"], indirect=True)
def test_booking_title_migration_revises_existing_facts(booking_store, reporting_store):
    checkout_id, historical_id = 1, 2
    stamp = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
    future = datetime.now(timezone.utc) + timedelta(minutes=10)
    snapshot_payload = {
        "film": {"id": 2000001, "title": "Only in Catalog"},
        "room": {"id": 2000003, "status": "ACTIVE"},
        "seats": [
            {"id": 1, "price": "75000.00", "status": "ACTIVE"},
            {"id": 2, "price": "75000.00", "status": "ACTIVE"},
        ],
    }
    with booking_store.begin() as conn:
        conn.execute(text("""
            INSERT INTO booking_sales_configurations(
                showtime_id, sales_version, digest, film_id, room_id, theater_id,
                show_date, start_time, end_time, status, snapshot, imported_at
            ) VALUES (
                1, 1, :digest, 2000001, 2000003, 2000004,
                CURRENT_DATE + 5, TIME '18:00', TIME '20:00', 'ACTIVE',
                CAST(:snapshot AS jsonb), :stamp
            )
        """), {"digest": "a" * 64, "snapshot": json.dumps(snapshot_payload), "stamp": stamp})
        conn.execute(text("""
            INSERT INTO booking_sales_gates(showtime_id, sales_version, epoch, action, is_open)
            VALUES (1, 1, 3, 'OPEN', true)
        """))
        for tbl in (
            "reservations", "bookings", "booking_details", "tickets",
            "seat_status", "booking_payment_receipts",
        ):
            conn.execute(text(f"ALTER TABLE {tbl} DISABLE TRIGGER USER"))
        conn.execute(text("""
            INSERT INTO reservations(id,user_id,showtime_id,sales_version,seat_ids,status,expires_at,created_at) VALUES
              ('res-title-1',1,1,1,'[1]','CONFIRMED',:future,:stamp),
              ('res-title-2',2,1,1,'[2]','CHECKOUT',:future,:stamp)
        """), {"future": future, "stamp": stamp})
        conn.execute(text("""
            INSERT INTO bookings(id,user_id,showtime_id,sales_version,catalog_film_snapshot,booking_date,
                total_amount,payment_method,payment_status,booking_status,created_at,expires_at,
                reservation_id,booking_version,currency) VALUES
              (:c_id,1,1,1,'{"title":"At checkout","image":"private-test-value"}',:stamp,75000.00,'VNPAY','PAID','CONFIRMED',:stamp,:future,'res-title-1',1,'VND'),
              (:h_id,2,1,1,'{}',:stamp,75000.00,'VNPAY','PENDING','PENDING',:stamp,:future,'res-title-2',1,'VND')
        """), {"c_id": checkout_id, "h_id": historical_id, "future": future, "stamp": stamp})
        conn.execute(text("""
            INSERT INTO seat_status(seat_id,showtime_id,status,version,hold_by_user_id,hold_expired_at,
                created_at,updated_at,sales_version,reservation_id) VALUES
              (1,1,'BOOKED',2,NULL,NULL,:stamp,:stamp,1,'res-title-1'),
              (2,1,'HOLD',1,2,:future,:stamp,:stamp,1,'res-title-2')
        """), {"future": future, "stamp": stamp})
        conn.execute(text("""
            INSERT INTO booking_details(id,booking_id,seat_id,price) VALUES
              (11,:c_id,1,75000.00),
              (12,:h_id,2,75000.00)
        """), {"c_id": checkout_id, "h_id": historical_id})
        conn.execute(text("""
            INSERT INTO tickets(id,booking_detail_id,ticket_code,status,issued_at,used_at) VALUES
              (101,11,'title-mig-ticket-1','ISSUED',:stamp,NULL)
        """), {"stamp": stamp})
        conn.execute(text("SELECT setval(pg_get_serial_sequence('tickets','id'), 101, true)"))
        conn.execute(text("""
            INSERT INTO booking_payment_receipts(payment_id,booking_id,booking_version,amount,outcome,reason,result,created_at) VALUES
              (1,:c_id,1,75000.00,'CONFIRMED','TICKETS_ISSUED','{}',:stamp)
        """), {"c_id": checkout_id, "stamp": stamp})
        for tbl in (
            "reservations", "bookings", "booking_details", "tickets",
            "seat_status", "booking_payment_receipts",
        ):
            conn.execute(text(f"ALTER TABLE {tbl} ENABLE TRIGGER USER"))
        conn.execute(text("""
            INSERT INTO report_dirty(kind, key)
            SELECT kind, key FROM reporting_export
            ON CONFLICT DO NOTHING
        """))

    def streamed_facts():
        with Session(booking_store) as db:
            return [
                EventEnvelope.model_validate(payload)
                for payload in db.scalars(
                    select(OutboxRecord.payload).where(
                        OutboxRecord.event_type == "ReportFactChanged.v1"
                    )
                )
            ]

    # Persist the pre-upgrade export using the historical capture tables.
    with Session(booking_store) as db, db.begin():
        generation = db.execute(
            text("SELECT generation FROM report_source_state WHERE id=1")
        ).scalar_one()
        rows = db.execute(text("""
            SELECT d.kind,d.key,d.version,d.changed_at,e.key IS NULL AS deleted,
                   coalesce(e.payload,'{}'::jsonb) AS payload
            FROM report_dirty d LEFT JOIN reporting_export e USING (kind,key)
            ORDER BY d.kind,d.key
        """)).mappings().all()
        db.execute(
            text("""
                INSERT INTO report_source_facts(kind,key,version,changed_at,deleted,payload)
                VALUES (:kind,:key,:version,:changed_at,:deleted,CAST(:payload AS jsonb))
            """),
            [{**row, "payload": json.dumps(row["payload"])} for row in rows],
        )
        initial_facts = [
            Fact(source="booking", generation=generation, **row).model_dump(mode="json")
            for row in rows
        ]
        for fact in initial_facts:
            enqueue(
                db,
                EventEnvelope(
                    event_type="ReportFactChanged.v1",
                    producer="reporting-source:booking",
                    aggregate_id=f"booking:{fact['kind']}:{fact['key']}",
                    aggregate_version=fact["version"],
                    correlation_id="reporting:booking",
                    data=fact,
                ),
                "public",
            )
    initial = dict(
        generation=str(generation),
        count=len(initial_facts),
        sha256=digest_facts(initial_facts),
    )
    previous_events = streamed_facts()
    previous = {event.aggregate_id: event for event in previous_events}
    with Session(reporting_store) as db, db.begin():
        for event in previous_events:
            receive(db, event)
        assert source_digest(db, "booking") == (initial["count"], initial["sha256"])

    booking_ini = (
        Path(__file__).resolve().parents[2] / "booking-service" / "alembic.ini"
    )
    command.upgrade(Config(str(booking_ini)), "head")
    updated = snapshot(booking_store, "booking")
    assert updated["generation"] == initial["generation"]
    assert updated["count"] == initial["count"]
    assert updated["sha256"] != initial["sha256"]

    prior_ids = {event.event_id for event in previous_events}
    updates = {
        event.aggregate_id: event
        for event in streamed_facts()
        if event.event_id not in prior_ids
    }
    assert {
        f"booking:booking:{checkout_id}",
        f"booking:booking:{historical_id}",
    } <= set(updates)
    with Session(reporting_store) as db, db.begin():
        for extra_id, extra in updates.items():
            if extra_id not in {
                f"booking:booking:{checkout_id}",
                f"booking:booking:{historical_id}",
            }:
                assert receive(db, extra)
        for booking_id, title in [
            (checkout_id, "At checkout"),
            (historical_id, "Only in Catalog"),
        ]:
            key = f"booking:booking:{booking_id}"
            old, new = previous[key], updates[key]
            assert "film_title" not in old.data["payload"]
            assert new.aggregate_version == old.aggregate_version + 1
            assert new.data["payload"] == {**old.data["payload"], "film_title": title}
            assert receive(db, new)
            assert receive(db, old) is False
        assert source_digest(db, "booking") == (updated["count"], updated["sha256"])


def test_report_api_auth_csv_and_stale_watermarks_without_source_http(reporting_store):
    with Session(reporting_store) as db:
        seed(db)
    user = dict(user_id=1, role="ADMIN", is_active=True, permissions=[])
    cfg = Settings(service_key=KEY)
    with TestClient(
        create_app(
            cfg,
            engine=reporting_store,
            auth_transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json=user)
            ),
        )
    ) as api:
        path = "/admin/reports?start_date=2026-11-02&end_date=2026-11-02"
        assert api.get(path).status_code == 401
        assert (
            api.get(path, headers={"Authorization": "Bearer test"}).status_code == 403
        )
        user["permissions"] = ["reports.view"]
        headers = {"Authorization": "Bearer test"}
        r = api.get(path, headers=headers)
        assert r.status_code == 200, r.text
        assert set(r.json()["watermarks"]) == set(SOURCES)
        assert (
            api.get(
                "/admin/reports?start_date=2026-11-02&end_date=2026-01-01",
                headers=headers,
            ).status_code
            == 422
        )
        csv = api.get(path.replace("/reports?", "/reports.csv?"), headers=headers)
        assert csv.status_code == 200 and "'=Safe film" in csv.text
        assert api.get("/health/ready").status_code == 200


def test_report_endpoints_scope_live_facts_in_postgresql(reporting_store, monkeypatch):
    import reporting_service.reports as reports

    stamp = datetime(2026, 11, 4, tzinfo=timezone.utc)
    monkeypatch.setattr(reports, "now", lambda: stamp)
    with Session(reporting_store) as db:
        generations = seed(db)

        def put(source, kind, key, payload, *, version=1, deleted=False):
            apply(
                db,
                Fact(
                    source=source,
                    generation=generations[source],
                    kind=kind,
                    key=str(key),
                    version=version,
                    changed_at=stamp,
                    deleted=deleted,
                    payload=payload,
                ),
            )

        original = {
            kind: db.get(Projection, (source, kind, str(key))).fact["payload"]
            for source, kind, key in [
                ("booking", "config", "10:1"),
                ("booking", "booking", 1),
                ("payment", "payment", 1),
                ("review", "review", 1),
            ]
        }
        # The first sale uses the matching historical config. Its current config
        # points to a different theater and contributes no seats to this report.
        put(
            "booking",
            "config",
            "10:2",
            {**original["config"], "sales_version": 2, "is_current": True, "theater_id": 9},
            version=2,
        )
        for show, film, theater, day, status, deleted in [
            (20, 1, 2, 3, "COMPLETED", False),
            (30, 2, 2, 2, "ACTIVE", False),
            (40, 1, 9, 2, "ACTIVE", False),
            (50, 1, 2, 1, "ACTIVE", False),
            (60, 1, 2, 4, "ACTIVE", False),
            (70, 1, 2, 2, "CANCELLED", False),
            (80, 1, 2, 2, "ACTIVE", True),
        ]:
            payload = dict(
                showtime_id=show,
                sales_version=1,
                is_current=True,
                film_id=film,
                theater_id=theater,
                show_date=f"2026-11-{day:02d}",
                status=status,
                active_seat_ids=[1, 2],
            )
            put(
                "booking",
                "config",
                f"{show}:1",
                {} if deleted else payload,
                deleted=deleted,
            )
            put("booking", "booked_seats", show, dict(showtime_id=show, seat_ids=[1]))
            put(
                "booking",
                "booking",
                show,
                (
                    {}
                    if show == 20
                    else {
                        **original["booking"],
                        "id": show,
                        "showtime_id": show,
                        "accepted_payment_id": show,
                    }
                ),
                deleted=show == 20,
            )
            put(
                "payment",
                "payment",
                show,
                {**original["payment"], "id": show, "booking_id": show},
            )

        for booking_id, mismatch in [
            (90, {"booking_id": 1}),
            (91, {"checkout_version": 2}),
            (92, {"currency": "USD"}),
            (93, {"amount": "184999.00"}),
            (94, None),
        ]:
            put(
                "booking",
                "booking",
                booking_id,
                {
                    **original["booking"],
                    "id": booking_id,
                    "showtime_id": 20,
                    "accepted_payment_id": booking_id,
                },
            )
            put(
                "payment",
                "payment",
                booking_id,
                (
                    {}
                    if mismatch is None
                    else {
                        **original["payment"],
                        "id": booking_id,
                        "booking_id": booking_id,
                        **mismatch,
                    }
                ),
                deleted=mismatch is None,
            )

        put("review", "review", 4, {**original["review"], "id": 4, "film_id": 3})
        put("review", "review", 5, {}, deleted=True)
        for state in db.scalars(select(SourceState)):
            state.verified_at = stamp
        db.commit()

    fact_rows = []

    class CountingCursor(cursor):
        def execute(self, statement, parameters=None):
            self.fact_query = "report_facts" in statement.lower()
            if self.fact_query:
                self.row_index = len(fact_rows)
                fact_rows.append(0)
            return super().execute(statement, parameters)

        def count(self, size):
            if self.fact_query:
                fact_rows[self.row_index] += size

        def fetchone(self):
            row = super().fetchone()
            self.count(int(row is not None))
            return row

        def fetchmany(self, *args):
            rows = super().fetchmany(*args)
            self.count(len(rows))
            return rows

        def fetchall(self):
            rows = super().fetchall()
            self.count(len(rows))
            return rows

    engine = create_engine(
        reporting_store.url, connect_args={"cursor_factory": CountingCursor}
    )
    user = dict(user_id=1, role="ADMIN", is_active=True, permissions=["reports.view"])
    app = create_app(
        Settings(service_key=KEY),
        engine=engine,
        auth_transport=httpx.MockTransport(lambda req: httpx.Response(200, json=user)),
    )
    dates = dict(start_date="2026-11-02", end_date="2026-11-03")
    params = dict(**dates, film_id=1, theater_id=2)
    headers = {"Authorization": "Bearer test"}
    try:
        with TestClient(app) as api:
            response = api.get("/admin/reports", params=params, headers=headers)
            assert response.status_code == 200, response.text
            data = response.json()
            assert Decimal(str(data["revenue"])) == Decimal("185000.00")
            assert (data["booking_count"], data["ticket_count"]) == (1, 2)
            assert (data["seat_slots"], data["occupied_seats"], data["occupancy"]) == (
                2,
                0,
                0,
            )
            assert data["sentiments"] == dict(
                positive=1, neutral=1, negative=0, total=3, pending=1, coverage=66.67
            )
            assert data["stale"] is False
            assert (data["by_film"][0]["film_id"], data["by_film"][0]["title"]) == (
                1,
                "=Safe film",
            )
            # One screening, one paid sale and one aggregate review row cross
            # the database boundary; the other projection facts stay in SQL.
            assert sum(fact_rows) == 3

            fact_rows.clear()
            response = api.get("/admin/reports.csv", params=params, headers=headers)
            assert response.status_code == 200, response.text
            header, row = response.text.lstrip("\ufeff").splitlines()
            assert header == "film_id,title,revenue_vnd,bookings,tickets,as_of,stale"
            assert row == f"1,'=Safe film,185000.00,1,2,{stamp.isoformat()},false"
            assert sum(fact_rows) == 3

            response = api.get(
                "/admin/reports", params=dict(**dates, film_id=3), headers=headers
            )
            assert response.status_code == 200, response.text
            assert response.json()["seat_slots"] == 0
            assert response.json()["sentiments"]["positive"] == 1

            response = api.get(
                "/admin/reports.csv",
                params=dict(**dates, film_id=3, theater_id=2),
                headers=headers,
            )
            assert response.status_code == 200, response.text
            assert response.text.lstrip("\ufeff").splitlines() == [header]
    finally:
        engine.dispose()


def test_report_reads_one_snapshot_as_projection_changes(reporting_store):
    with Session(reporting_store) as db:
        seed(db)
        booking = db.get(Projection, ("booking", "booking", "1")).fact

    changed = False

    def replace_after_readiness(conn, cursor, statement, parameters, context, many):
        nonlocal changed
        if changed or "from report_sources" not in statement.lower():
            return
        changed = True
        with Session(reporting_store) as writer, writer.begin():
            apply(writer, {**booking, "version": 2, "deleted": True, "payload": {}})

    user = dict(user_id=1, role="ADMIN", is_active=True, permissions=["reports.view"])
    app = create_app(
        Settings(service_key=KEY),
        engine=reporting_store,
        auth_transport=httpx.MockTransport(lambda req: httpx.Response(200, json=user)),
    )
    dates = dict(start_date="2026-11-02", end_date="2026-11-02")
    headers = {"Authorization": "Bearer test"}
    event.listen(reporting_store, "after_cursor_execute", replace_after_readiness)
    try:
        with TestClient(app) as api:
            first = api.get("/admin/reports", params=dates, headers=headers)
            assert first.status_code == 200, first.text
            assert changed
            assert first.json()["booking_count"] == 1
            assert first.json()["watermarks"]["booking"]["verified_at"]

            second = api.get("/admin/reports", params=dates, headers=headers)
            assert second.status_code == 200, second.text
            assert second.json()["booking_count"] == 0
            assert second.json()["watermarks"]["booking"]["verified_at"] is None
    finally:
        event.remove(reporting_store, "after_cursor_execute", replace_after_readiness)


@pytest.mark.parametrize("has_booking_titles", [True, False])
def test_report_missing_catalog_label_keeps_paid_sales_in_json_and_csv(
    reporting_store, has_booking_titles
):
    with Session(reporting_store) as db:
        seed(db)
        booking = db.get(Projection, ("booking", "booking", "1")).fact
        payment = db.get(Projection, ("payment", "payment", "1")).fact
        for booking_id, status, title in [
            (7, "CONFIRMED", "=Latest checkout title"),
            (4, "CONFIRMED", "Older checkout title"),
            (8, "PENDING", "Ignore this booking"),
        ]:
            payload = {
                **booking["payload"],
                "id": booking_id,
                "booking_status": status,
                "accepted_payment_id": booking_id,
                "seats": [],
            }
            if has_booking_titles:
                payload["film_title"] = title
            apply(db, {**booking, "key": str(booking_id), "payload": payload})
            apply(
                db,
                {
                    **payment,
                    "key": str(booking_id),
                    "payload": {
                        **payment["payload"],
                        "id": booking_id,
                        "booking_id": booking_id,
                    },
                },
            )
        filters = Filters(start_date=date(2026, 11, 2), end_date=date(2026, 11, 2))
        assert report(db, filters)["by_film"][0]["title"] == "=Safe film"
        catalog = db.get(Projection, ("catalog", "film", "1")).fact
        apply(db, {**catalog, "version": 2, "deleted": True, "payload": {}})
        for state in db.scalars(select(SourceState)):
            state.verified_at = datetime.now(timezone.utc)
        db.commit()

    user = dict(user_id=1, role="ADMIN", is_active=True, permissions=["reports.view"])
    with TestClient(
        create_app(
            Settings(service_key=KEY),
            engine=reporting_store,
            auth_transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json=user)
            ),
        )
    ) as api:
        range_query = "?start_date=2026-11-02&end_date=2026-11-02"
        headers = {"Authorization": "Bearer test"}
        response = api.get("/admin/reports" + range_query, headers=headers)
        assert response.status_code == 200, response.text
        data = response.json()
        title = "=Latest checkout title" if has_booking_titles else "Phim #1"
        assert data["stale"] is True
        assert all(state["verified_at"] for state in data["watermarks"].values())
        assert Decimal(str(data["revenue"])) == 555000
        (row,) = data["by_film"]
        assert Decimal(str(row["revenue"])) == 555000
        assert (row["film_id"], row["title"], row["bookings"], row["tickets"]) == (
            1,
            title,
            3,
            2,
        )
        response = api.get("/admin/reports.csv" + range_query, headers=headers)
        assert response.status_code == 200, response.text
        escaped_title = "'" + title if has_booking_titles else title
        assert f"1,{escaped_title},555000.00,3,2," in response.text
        assert response.text.rstrip().endswith(",true")


def test_known_business_events_wait_for_all_snapshots_then_skip_inbox(reporting_store):
    with Session(reporting_store) as db:
        seed(db)
        db.get(SourceState, "review").bootstrapped = False
        db.commit()

    events = [
        EventEnvelope(
            event_type=kind,
            producer="legacy-test",
            aggregate_id="1",
            aggregate_version=1,
            correlation_id="test",
            data={},
        )
        for kind in (
            "BookingConfirmed.v1",
            "CheckoutCreated.v1",
            "BookingExpired.v1",
            "PaymentCaptured.v1",
            "PaymentBookingResult.v1",
            "ReviewChanged.v1",
            "ReviewSentimentUpdated.v1",
        )
    ]
    for event in events:
        with pytest.raises(RetryableEventError), Session(
            reporting_store
        ) as db, db.begin():
            receive(db, event)

    with Session(reporting_store) as db, db.begin():
        db.get(SourceState, "review").bootstrapped = True
        before = {source: source_digest(db, source) for source in SOURCES}
        for event in events + events:
            receive(db, event)
        assert db.scalars(select(InboxRecord)).all() == []
        assert {source: source_digest(db, source) for source in SOURCES} == before
        with pytest.raises(ValueError, match="Unsupported reporting event"):
            receive(db, events[0].model_copy(update={"event_type": "UnknownEvent.v1"}))


def reporting_delivery(channel, event_id):
    queue = "reporting.bootstrap.v1"
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        method, properties, body = channel.basic_get(queue, auto_ack=False)
        if method is None:
            time.sleep(0.02)
        elif properties.message_id == str(event_id):
            return method, body
    pytest.fail(f"Expected delivery {event_id} on {queue}")


def test_real_reporting_transport_redelivery_and_owner_topic_permissions(
    reporting_store,
):
    with Session(reporting_store) as db:
        gens = seed(db)
        fact = db.get(Projection, ("booking", "booking", "1")).fact
    fact = {
        **fact,
        "version": 2,
        "payload": {**fact["payload"], "booking_status": "CANCELLED"},
    }
    envelope = EventEnvelope(
        event_type="ReportFactChanged.v1",
        producer="reporting-source:booking",
        aggregate_id="booking:booking:1",
        aggregate_version=2,
        correlation_id="test",
        data=fact,
    )
    operator = connect(os.environ["TEST_AMQP_OPERATOR_PUBLIC"])
    channel = operator.channel()
    publisher = Publisher(
        os.environ["TEST_AMQP_REPORTING_BOOKING"],
        os.environ["TEST_AMQP_REPORTING_BOOKING"],
    )
    try:
        publisher("public", envelope)
        method, body = reporting_delivery(channel, envelope.event_id)
        with Session(reporting_store) as db, db.begin():
            assert receive(db, EventEnvelope.model_validate_json(body))
        channel.close()
        channel = operator.channel()
        method, body = reporting_delivery(channel, envelope.event_id)
        assert method.redelivered
        with Session(reporting_store) as db, db.begin():
            assert receive(db, EventEnvelope.model_validate_json(body)) is False
        channel.basic_ack(method.delivery_tag)

        with Session(reporting_store) as db:
            count, digest = source_digest(db, "booking")
        as_of = datetime.now(timezone.utc)
        heartbeat = EventEnvelope(
            event_type="ReportHeartbeat.v1",
            producer=envelope.producer,
            aggregate_id="booking:heartbeat",
            aggregate_version=1,
            correlation_id="test",
            data=dict(
                source="booking",
                generation=str(gens["booking"]),
                count=count,
                sha256=digest,
                as_of=as_of.isoformat(),
            ),
        )
        publisher("public", heartbeat)
        method, body = reporting_delivery(channel, heartbeat.event_id)
        with Session(reporting_store) as db, db.begin():
            receive(db, EventEnvelope.model_validate_json(body))
        channel.basic_nack(method.delivery_tag, requeue=True)
        method, body = reporting_delivery(channel, heartbeat.event_id)
        assert method.redelivered
        with Session(reporting_store) as db, db.begin():
            receive(db, EventEnvelope.model_validate_json(body))
            assert db.get(SourceState, "booking").verified_at == as_of
            assert (
                db.get(InboxRecord, ("reporting.facts.v1", str(heartbeat.event_id)))
                is None
            )
        channel.basic_ack(method.delivery_tag)

        for message in (envelope, heartbeat):
            with pytest.raises(pika.exceptions.ChannelClosedByBroker):
                publisher(
                    "public",
                    message.model_copy(update={"producer": "reporting-source:payment"}),
                )
        with Session(reporting_store) as db:
            assert (
                db.get(Projection, ("booking", "booking", "1")).fact["payload"][
                    "booking_status"
                ]
                == "CANCELLED"
            )
    finally:
        publisher.close()
        operator.close()


def test_checkpoint_digest_detects_missing_entity_instead_of_claiming_freshness(
    reporting_store,
):
    with Session(reporting_store) as db:
        gens = seed(db)
    event = EventEnvelope(
        event_type="ReportCheckpoint.v1",
        producer="reporting-source:booking",
        aggregate_id="booking:checkpoint",
        aggregate_version=1,
        correlation_id="test",
        data=dict(
            source="booking",
            generation=str(gens["booking"]),
            sha256="0" * 64,
            count=0,
            as_of=datetime.now(timezone.utc).isoformat(),
        ),
    )
    with Session(reporting_store) as db, db.begin():
        receive(db, event)
    with Session(reporting_store) as db:
        assert db.get(SourceState, "booking").verified_at is None


def test_direct_ai_review_adapters_remain_functional_without_legacy(monkeypatch):
    from ai_service.read_client import ReadSession
    from ai_service.config import Settings as AISettings
    from ai_service.schemas import ToolContext, ToolCall
    from review_service.read_client import ReadClient
    from review_service.config import Settings as ReviewSettings

    hosts = []

    def transport(req):
        hosts.append(req.url.host)
        assert req.url.host != "fastapi"
        path = req.url.path
        if path.endswith("/films/batch"):
            return httpx.Response(200, json=[dict(id=1, title="Phim", image=None)])
        if path.endswith("/theaters/matches") or path.endswith("/films/matches"):
            return httpx.Response(
                200, json=[dict(id=1, name="Phim" if "/films/" in path else "Rạp")]
            )
        if path == "/theaters/1":
            return httpx.Response(200, json=dict(id=1, name="Rạp"))
        if path.endswith("/context"):
            return httpx.Response(200, json=dict(valid=True))
        if path.endswith("/tool"):
            return httpx.Response(
                200,
                json=[
                    dict(
                        id="seats:1",
                        title="Ghế trống",
                        text="2/2",
                        url="/seat-selection/1",
                        kind="live",
                    )
                ],
            )
        if path.endswith("/profiles"):
            return httpx.Response(200, json=[dict(id=1, username="Khán giả")])
        if path.endswith("/verified"):
            return httpx.Response(
                200, json=[dict(user_id=1, film_id=1, verified_purchase=True)]
            )
        if path.endswith("/candidates"):
            return httpx.Response(200, json=[1])
        raise AssertionError(path)

    with httpx.Client(transport=httpx.MockTransport(transport)) as http:
        ai = ReadSession(
            http,
            AISettings(
                database_url="sqlite://",
                redis_url="redis://localhost",
                service_key=KEY,
                direct_reads_enabled=True,
            ),
        )
        assert ai.matches("Phim Rạp").film_id[0].id == 1
        assert ai.names(ToolContext(film_id=1, theater_id=1)).film_name == "Phim"
        assert (
            ai.run(
                ToolCall(
                    name="get_seat_availability", context=ToolContext(showtime_id=1)
                ),
                False,
            )[0]["url"]
            == "/seat-selection/1"
        )
        review = ReadClient(
            http,
            ReviewSettings(
                database_url="sqlite://",
                identity_origin="http://identity-service:8084",
                service_key=KEY,
                direct_reads_enabled=True,
            ),
        )
        from types import SimpleNamespace

        assert review.authors([SimpleNamespace(user_id=1, film_id=1)])[
            (1, 1)
        ].verified_purchase
        assert review.candidates()[0].id == 1
    assert set(hosts) == {
        "catalog-service",
        "cinema-service",
        "booking-service",
        "identity-service",
    }


def test_reporting_auth_outage_fails_closed_with_projection_unchanged(reporting_store):
    with Session(reporting_store) as db:
        seed(db)
    cfg = Settings(service_key=KEY)
    with TestClient(
        create_app(
            cfg,
            engine=reporting_store,
            auth_transport=httpx.MockTransport(lambda req: httpx.Response(503)),
        )
    ) as api:
        response = api.get(
            "/admin/reports?start_date=2026-11-02&end_date=2026-11-02",
            headers={"Authorization": "Bearer test"},
        )
        assert response.status_code == 503
        assert api.get("/health/ready").status_code == 200
    with Session(reporting_store) as db:
        assert (
            db.get(Projection, ("booking", "booking", "1")).fact["payload"][
                "booking_status"
            ]
            == "CONFIRMED"
        )
