from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text


@pytest.mark.parametrize("cinema_store", ["cinema_007"], indirect=True)
def test_synchronous_sales_upgrade_preserves_cinema_data_and_current_acknowledgements(cinema_store):
    with cinema_store.begin() as connection:
        connection.execute(text("""
            INSERT INTO theaters (id, name, address, city, technologies)
            VALUES (1, 'Cinema', 'Address', 'City', '{"audio":"Dolby"}');
            INSERT INTO cinema_rooms (id, theater_id, name, capacity, room_type_id, status, operation_id)
            SELECT 1, 1, 'Room 1', 10, id, 'ACTIVE', 'prior-edit' FROM room_types WHERE code = 'IMAX';
            INSERT INTO seat_types (id, room_id, name, base_price) VALUES (1, 1, 'Standard', 85000.25);
            INSERT INTO seats (id, room_id, seat_type_id, seat_name, status) VALUES (1, 1, 1, 'A1', 'ACTIVE');
            INSERT INTO showtimes (
                id, film_id, room_id, format_id, show_date, start_time, end_time,
                sales_version, control_epoch, sales_state, catalog_film_snapshot
            ) VALUES
                (1, 11, 1, 2, '2099-01-01', '18:00', '20:00', 2, 5, 'OPEN', '{"title":"First film"}'),
                (2, 12, 1, 2, '2099-01-02', '18:00', '20:00', 2, 6, 'PUBLISHING', '{"title":"Second film"}'),
                (3, 13, 1, 2, '2099-01-03', '18:00', '20:00', 2, 7, 'CLOSED', '{"title":"Third film"}'),
                (4, 14, 1, 2, '2099-01-04', '18:00', '20:00', 0, 0, 'CLOSED', '{}');
            INSERT INTO sales_publications (showtime_id, sales_version, digest, snapshot, acknowledged, created_at)
            VALUES
                (1, 1, 'old', '{}', FALSE, CURRENT_TIMESTAMP),
                (1, 2, 'current', '{}', TRUE, CURRENT_TIMESTAMP),
                (2, 1, 'old', '{}', TRUE, CURRENT_TIMESTAMP),
                (2, 2, 'current', '{}', FALSE, CURRENT_TIMESTAMP),
                (3, 1, 'old', '{}', TRUE, CURRENT_TIMESTAMP);
            INSERT INTO cinema_operations (
                id, room_id, kind, payload, progress, phase, status, message, actor_id, created_at, updated_at
            ) VALUES ('prior-edit', 1, 'PRICE_UPDATE', '{}', '{}', 'PUBLISHING', 'RETRY',
                      'Previous operation', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP);
        """))
        preserved_tables = ("theaters", "room_types", "cinema_rooms", "seat_types", "seats", "showtimes")
        before = {
            name: connection.execute(text(f"SELECT to_jsonb(row) FROM {name} AS row ORDER BY id")).scalars().all()
            for name in preserved_tables
        }
        before["cinema_rooms"][0].pop("operation_id")

    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "cinema_008")

    with cinema_store.begin() as connection:
        schema = inspect(connection)
        assert not schema.has_table("sales_publications")
        assert not schema.has_table("cinema_operations")
        assert "operation_id" not in {column["name"] for column in schema.get_columns("cinema_rooms")}
        assert connection.scalar(text("SELECT to_regprocedure('cinema_publication_immutable()')")) is None
        ack_column = next(column for column in schema.get_columns("showtimes") if column["name"] == "sales_acknowledged")
        assert not ack_column["nullable"]
        assert ack_column["default"] == "false"

        after = {
            name: connection.execute(text(f"SELECT to_jsonb(row) FROM {name} AS row ORDER BY id")).scalars().all()
            for name in preserved_tables
        }
        assert [show.pop("sales_acknowledged") for show in after["showtimes"]] == [True, False, False, False]
        assert after == before
        assert connection.scalar(text("""
            INSERT INTO showtimes (id, film_id, room_id, format_id, show_date, start_time, end_time)
            VALUES (5, 15, 1, 2, '2099-01-05', '18:00', '20:00')
            RETURNING sales_acknowledged
        """)) is False
