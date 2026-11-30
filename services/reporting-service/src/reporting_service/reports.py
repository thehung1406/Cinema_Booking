from datetime import datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select, text

from .config import SOURCES
from .models import SourceState, now

# The gate names the current config. Historical bookings join their own config
# instead, so a gate change does not move past sales between reports.
_CURRENT_CONFIGS = """
WITH matched_configs AS (
    SELECT key, fact->'payload' AS payload
    FROM report_facts
    WHERE {config_scope}
), current_configs AS (
    SELECT c.payload
    FROM matched_configs AS c
    JOIN report_facts AS g
      ON g.source = 'booking' AND g.kind = 'gate' AND g.deleted IS FALSE
     AND g.key = c.payload->>'showtime_id'
     AND c.key = (g.fact->'payload'->>'showtime_id') || ':' ||
                 (g.fact->'payload'->>'sales_version')
)
"""


def _ready(states):
    return set(SOURCES).issubset(row.source for row in states if row.bootstrapped)


def readiness(db):
    return _ready(db.scalars(select(SourceState)))


def _config_scope(filters):
    predicates = []
    parameters = {
        "start_date": filters.start_date.isoformat(),
        "end_date": filters.end_date.isoformat(),
    }
    if filters.film_id is not None:
        predicates.append("AND fact->'payload'->>'film_id' = :film_id")
        parameters["film_id"] = str(filters.film_id)
    if filters.theater_id is not None:
        predicates.append("AND fact->'payload'->>'theater_id' = :theater_id")
        parameters["theater_id"] = str(filters.theater_id)

    return (
        f"""
        source = 'booking' AND kind = 'config' AND deleted IS FALSE
        AND fact->'payload'->>'status' <> 'CANCELLED'
        AND (fact->'payload'->>'show_date') COLLATE "C" BETWEEN :start_date AND :end_date
        {' '.join(predicates)}
    """,
        parameters,
    )


def _current_slots(db, config_scope, parameters):
    statement = text(_CURRENT_CONFIGS.format(config_scope=config_scope) + """
        SELECT c.payload->>'showtime_id' AS showtime_id,
               c.payload->'active_seat_ids' AS active_seat_ids,
               b.fact->'payload'->'seat_ids' AS booked_seat_ids
        FROM current_configs AS c
        LEFT JOIN report_facts AS b
          ON b.source = 'booking' AND b.kind = 'booked_seats' AND b.deleted IS FALSE
         AND b.key = c.payload->>'showtime_id'
    """)
    rows = db.execute(statement, parameters, execution_options={"yield_per": 256})
    seat_slots = 0
    booked_slots = {}
    for showtime_id, active_seat_ids, booked_seat_ids in rows:
        active = set(active_seat_ids)
        seat_slots += len(active)
        if booked_seat_ids:
            seats = active.intersection(booked_seat_ids)
            if seats:
                booked_slots[showtime_id] = seats
    return seat_slots, booked_slots


def _eligible_bookings(db, config_scope, parameters):
    # Extract the film ID once per config. The payload may contain thousands
    # of seats, and materialization keeps that JSON out of the sales join.
    # Keep the indexed booking and payment lookups correlated to their keys.
    statement = text(f"""
        WITH matched_configs AS MATERIALIZED (
            SELECT key, fact->'payload'->>'film_id' AS film_id
            FROM report_facts
            WHERE {config_scope}
        )
        SELECT CAST(c.film_id AS integer) AS film_id,
               CAST(b.fact->'payload'->>'id' AS integer) AS booking_id,
               b.fact->'payload'->>'showtime_id' AS showtime_id,
               b.fact->'payload'->>'total_amount' AS total_amount,
               b.fact->'payload'->'seats' AS seats,
               b.fact->'payload'->'film_title' AS booking_title,
               f.fact->'payload'->'title' AS catalog_title
        FROM matched_configs AS c
        JOIN LATERAL (
            SELECT fact
            FROM report_facts
            WHERE source = 'booking' AND kind = 'booking' AND deleted IS FALSE
              AND ((fact->'payload'->>'showtime_id') || ':' ||
                   (fact->'payload'->>'sales_version')) = c.key
              AND fact->'payload'->>'booking_status' = 'CONFIRMED'
              AND fact->'payload'->>'payment_status' = 'PAID'
            OFFSET 0
        ) AS b ON TRUE
        JOIN LATERAL (
            SELECT 1
            FROM report_facts AS p
            WHERE p.source = 'payment' AND p.kind = 'payment' AND p.deleted IS FALSE
              AND p.key = b.fact->'payload'->>'accepted_payment_id'
              AND p.fact->'payload'->>'status' = 'PAID'
              AND p.fact->'payload'->>'booking_id' = b.fact->'payload'->>'id'
              AND (p.fact->'payload'->>'checkout_version')
                  IS NOT DISTINCT FROM (b.fact->'payload'->>'accepted_checkout_version')
              AND p.fact->'payload'->>'currency' = 'VND'
              AND CAST(p.fact->'payload'->>'amount' AS numeric)
                  = CAST(b.fact->'payload'->>'total_amount' AS numeric)
            LIMIT 1
        ) AS paid ON TRUE
        LEFT JOIN report_facts AS f
          ON f.source = 'catalog' AND f.kind = 'film' AND f.deleted IS FALSE
         AND f.key = c.film_id
    """)
    return db.execute(statement, parameters, execution_options={"yield_per": 256})


def _sentiments(db, filters, config_scope, config_parameters, clock):
    tz = ZoneInfo("Asia/Ho_Chi_Minh")
    parameters = {
        "review_start": datetime.combine(filters.start_date, time.min, tzinfo=tz),
        "review_end": datetime.combine(
            filters.end_date + timedelta(days=1), time.min, tzinfo=tz
        ),
        "clock": clock,
    }
    statement_prefix = ""
    film_scope = ""
    if filters.theater_id is not None:
        statement_prefix = _CURRENT_CONFIGS.format(config_scope=config_scope)
        parameters.update(config_parameters)
        film_scope = """
            AND EXISTS (
                SELECT 1
                FROM current_configs AS c
                WHERE c.payload->>'film_id' = r.fact->'payload'->>'film_id'
            )
        """
    elif filters.film_id is not None:
        film_scope = "AND r.fact->'payload'->>'film_id' = :film_id"
        parameters["film_id"] = str(filters.film_id)

    statement = text(statement_prefix + f"""
        SELECT count(*) AS total,
               count(*) FILTER (WHERE analyzed_label = 'positive') AS positive,
               count(*) FILTER (WHERE analyzed_label = 'neutral') AS neutral,
               count(*) FILTER (WHERE analyzed_label = 'negative') AS negative
        FROM (
            SELECT CASE
                WHEN r.fact->'payload'->>'sentiment_status' = 'succeeded'
                 AND r.fact->'payload'->>'sentiment_version'
                     = r.fact->'payload'->>'content_version'
                THEN r.fact->'payload'->>'label'
            END AS analyzed_label
            FROM report_facts AS r
            WHERE r.source = 'review' AND r.kind = 'review' AND r.deleted IS FALSE
              AND r.fact->'payload'->>'is_deleted' = 'false'
              AND r.fact->'payload'->>'moderation_status' = 'approved'
              AND CAST(r.fact->'payload'->>'updated_at' AS timestamptz) >= :review_start
              AND CAST(r.fact->'payload'->>'updated_at' AS timestamptz) < :review_end
              AND CAST(r.fact->'payload'->>'updated_at' AS timestamptz) <= :clock
              {film_scope}
        ) AS reviews
    """)
    sentiments = dict(db.execute(statement, parameters).mappings().one())
    analyzed = sentiments["positive"] + sentiments["neutral"] + sentiments["negative"]
    total = sentiments["total"]
    sentiments.update(
        pending=total - analyzed,
        coverage=round(100 * analyzed / total, 2) if total else 0,
    )
    return sentiments


def report(db, filters, stale_seconds=60):
    states = list(db.scalars(select(SourceState).order_by(SourceState.source)))
    if not _ready(states):
        raise HTTPException(503, "Đang nạp dữ liệu báo cáo")

    clock = now()
    config_scope, parameters = _config_scope(filters)
    seat_slots, booked_slots = _current_slots(db, config_scope, parameters)
    sales = {}
    booking_titles = {}
    occupied_seats = 0
    for b in _eligible_bookings(db, config_scope, parameters):
        film_id = b.film_id
        if isinstance(b.booking_title, str) and b.booking_title.strip():
            candidate = (b.booking_id, b.booking_title.strip())
            booking_titles[film_id] = max(
                booking_titles.get(film_id, candidate), candidate
            )
        item = sales.setdefault(
            film_id,
            dict(
                film_id=film_id,
                revenue=Decimal(0),
                bookings=0,
                tickets=0,
                title=b.catalog_title,
            ),
        )
        item["revenue"] += Decimal(b.total_amount)
        item["bookings"] += 1
        uncounted_seats = booked_slots.get(b.showtime_id)
        for seat in b.seats:
            if seat["valid_ticket"]:
                item["tickets"] += 1
                if uncounted_seats and seat["seat_id"] in uncounted_seats:
                    uncounted_seats.remove(seat["seat_id"])
                    occupied_seats += 1

    missing_catalog_label = False
    for film_id, item in sales.items():
        title = item["title"]
        if not isinstance(title, str) or not title.strip():
            missing_catalog_label = True
            item["title"] = booking_titles.get(film_id, (None, f"Phim #{film_id}"))[1]

    sentiments = _sentiments(db, filters, config_scope, parameters, clock)
    watermarks = {
        s.source: dict(
            snapshot_at=s.snapshot_at,
            checkpoint_at=s.checkpoint_at,
            verified_at=s.verified_at,
            observed_at=s.observed_at,
        )
        for s in states
    }
    stale = missing_catalog_label or any(
        not s.verified_at or (clock - s.verified_at).total_seconds() > stale_seconds
        for s in states
    )
    return dict(
        revenue=sum((v["revenue"] for v in sales.values()), Decimal(0)),
        booking_count=sum(v["bookings"] for v in sales.values()),
        ticket_count=sum(v["tickets"] for v in sales.values()),
        seat_slots=seat_slots,
        occupied_seats=occupied_seats,
        occupancy=round(100 * occupied_seats / seat_slots, 2) if seat_slots else 0,
        by_film=[sales[k] for k in sorted(sales)],
        sentiments=sentiments,
        as_of=min((s.verified_at or s.snapshot_at for s in states)),
        filters=filters.model_dump(),
        watermarks=watermarks,
        stale=stale,
    )
