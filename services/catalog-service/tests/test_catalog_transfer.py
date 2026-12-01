import os
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import MetaData, Table, create_engine, text
from sqlalchemy.orm import Session

from catalog_service.migrate import TABLES, transfer
from catalog_service.models import Film


def test_actual_source_copy_preserves_catalog_money_and_sequences(catalog_store):
    root = create_engine(os.environ["TEST_POSTGRES_URL"])
    schema = "catalog_copy_test_" + uuid4().hex
    with root.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    source = create_engine(os.environ["TEST_POSTGRES_URL"], connect_args={"options": f"-csearch_path={schema}"})
    try:
        metadata = MetaData()
        for name in TABLES:
            Table(name, metadata, autoload_with=root, resolve_fks=False)
        metadata.create_all(source)
        with source.begin() as conn:
            conn.execute(metadata.tables["genres"].insert().values(id=1, name="Drama"))
            conn.execute(metadata.tables["formats"].insert().values(id=1, code="2D", name="2D"))
            conn.execute(metadata.tables["films"].insert().values(
                id=41, title="Historical film", duration_minutes=120,
                release_date=date.today(), end_date=date.today() + timedelta(days=30),
            ))
            conn.execute(metadata.tables["film_genres"].insert().values(film_id=41, genre_id=1))
            conn.execute(metadata.tables["film_formats"].insert().values(film_id=41, format_id=1))
            conn.execute(metadata.tables["food_items"].insert(), [
                dict(id=1, name="Drink", description="", category="DRINK", price=Decimal("12345.67"), is_active=True),
                dict(id=2, name="Combo", description="", category="COMBO", price=Decimal("23456.78"), is_active=False),
            ])
            conn.execute(metadata.tables["combo_items"].insert().values(id=9, combo_id=2, food_item_id=1, quantity=2))
            for name in ("genres", "formats", "films", "food_items", "combo_items"):
                conn.execute(text("SELECT setval(pg_get_serial_sequence(:name,'id'),100000,true)"), {"name": name})
        with pytest.raises(ValueError):
            transfer(source, catalog_store, apply=True)
        with pytest.raises(ValueError):
            transfer(source, catalog_store)
        result = transfer(source, catalog_store, apply=True, frozen=True)
        assert result["verified"] and result["copied"]
        assert set(result["tables"].keys()) == set(TABLES)
        assert result["tables"]["films"]["rows"] == 1
        assert result["tables"]["food_items"]["rows"] == 2
        assert result["tables"]["combo_items"]["rows"] == 1
        assert transfer(source, catalog_store)["verified"]
        assert not transfer(source, catalog_store, apply=True, frozen=True)["copied"]
        with Session(catalog_store) as db:
            assert db.get(Film, 41).formats == ["2D"]
            assert db.execute(text("SELECT price FROM food_items WHERE id=1")).scalar_one() == Decimal("12345.67")
            fresh = Film(title="New", duration_minutes=100)
            db.add(fresh)
            db.commit()
            assert fresh.id > 100000
        with pytest.raises(ValueError):
            transfer(source, catalog_store, apply=True, frozen=True)
    finally:
        source.dispose()
        with root.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        root.dispose()
