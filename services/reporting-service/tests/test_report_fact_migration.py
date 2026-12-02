from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import select, text

from cinema_platform.events import fingerprint
from reporting_service.models import Projection


@pytest.mark.parametrize("reporting_store",["reporting_003"],indirect=True)
def test_report_fact_indexes_upgrade_from_reporting_003(reporting_store):
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    assert ScriptDirectory.from_config(config).get_heads() == ["reporting_084"]

    facts = Projection.__table__
    select_facts = select(facts).order_by(facts.c.kind, facts.c.key)
    select_indexes = text("""
        SELECT indexname FROM pg_indexes
        WHERE schemaname = current_schema() AND tablename = 'report_facts'
    """)
    new_indexes = {
        "ix_report_facts_config_show_date",
        "ix_report_facts_config_film_show_date",
        "ix_report_facts_config_theater_show_date",
        "ix_report_facts_booking_show_date",
        "ix_report_facts_booking_film_show_date",
        "ix_report_facts_booking_theater_show_date",
    }

    stamp = datetime(2026, 11, 2, tzinfo=timezone.utc)
    generation = str(uuid4())
    rows = []
    for kind, key, deleted, payload in [
        (
            "config",
            "42:1",
            False,
            dict(
                showtime_id=42,
                sales_version=1,
                show_date="2026-11-02",
                film_id=3,
                theater_id=5,
            ),
        ),
        ("config", "42:2", True, {}),
        ("booking", "11", False, dict(showtime_id=42, sales_version=1)),
        ("booking", "12", True, {}),
    ]:
        fact = dict(
            source="booking",
            kind=kind,
            key=key,
            version=1,
            deleted=deleted,
            generation=generation,
            changed_at=stamp.isoformat(),
            payload=payload,
        )
        rows.append(
            dict(
                source=fact["source"],
                kind=kind,
                key=key,
                version=fact["version"],
                deleted=deleted,
                fact=fact,
                sha256=fingerprint(fact),
                received_at=stamp,
            )
        )

    with reporting_store.begin() as conn:
        assert new_indexes.isdisjoint(conn.scalars(select_indexes).all())
        conn.execute(facts.insert(), rows)
        original_facts = conn.execute(select_facts).all()

    command.upgrade(config, "head")
    with reporting_store.connect() as conn:
        assert new_indexes <= set(conn.scalars(select_indexes).all())
        assert conn.execute(select_facts).all() == original_facts
