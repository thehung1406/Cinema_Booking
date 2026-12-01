import json
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from cinema_service.models import CinemaRoom


def upgrade_room_types():
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "cinema_006")


def insert_legacy_rooms(connection, codes):
    connection.execute(text("INSERT INTO theaters (id, name, address, city) VALUES (1, 'Cinema', 'Address', 'City')"))
    connection.execute(text("""
        INSERT INTO cinema_rooms (id, theater_id, name, capacity, room_type, status, deleted_at)
        VALUES (:id, 1, :name, 10, :code, 'ACTIVE', CASE WHEN :deleted THEN CURRENT_TIMESTAMP END)
    """), [
        {"id": room_id, "name": f"Room {room_id}", "code": code, "deleted": deleted}
        for room_id, (code, deleted) in enumerate(codes, start=1)
    ])


def insert_legacy_operations(connection, operations):
    connection.execute(text("""
        INSERT INTO cinema_operations (
            id, room_id, kind, payload, progress, phase, status, message, actor_id, created_at, updated_at
        ) VALUES (
            :id, 1, :kind, CAST(:payload AS json), '{"rooms": [1]}', :phase, :status,
            'Record from cinema_005', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
        )
    """), [
        {"id": operation_id, "kind": kind, "phase": phase, "status": status, "payload": json.dumps(payload)}
        for operation_id, (kind, phase, status, payload) in operations.items()
    ])


@pytest.mark.parametrize("cinema_store", ["cinema_005"], indirect=True)
def test_room_type_upgrade_preserves_history_and_converts_unapplied_updates(cinema_store):
    base_payload = {"name": "Edited room", "theater_id": 1, "capacity": 10, "status": "ACTIVE"}
    operations = {
        "closing": ("ROOM_UPDATE", "CLOSING", "PENDING", {**base_payload, "room_type": "\t dolby cinema\r\n"}),
        "draining": ("ROOM_UPDATE", "DRAINING", "WAITING", {**base_payload, "room_type": "\u00a0Laser\u2009"}),
        "applying": ("ROOM_UPDATE", "APPLYING", "RETRY", {**base_payload, "room_type": None}),
        "whitespace-only": ("ROOM_UPDATE", "APPLYING", "PENDING", {**base_payload, "room_type": "\t\x1c\u3000"}),
        "legacy-omission": ("ROOM_UPDATE", "CLOSING", "PENDING", base_payload),
        "existing-id": ("ROOM_UPDATE", "DRAINING", "RETRY", {**base_payload, "room_type_id": 1, "room_type": "X" * 31}),
        "existing-null-id": ("ROOM_UPDATE", "DRAINING", "RETRY", {**base_payload, "room_type_id": None, "room_type": "IGNORE"}),
        "published": ("ROOM_UPDATE", "PUBLISHING", "RETRY", {**base_payload, "room_type": " PUBLISHING "}),
        "finalizing": ("ROOM_UPDATE", "CATALOG_FINALIZE", "PENDING", {**base_payload, "room_type": "FINISHING"}),
        "failed": ("ROOM_UPDATE", "APPLYING", "FAILED", {**base_payload, "room_type": "X" * 31}),
        "done": ("ROOM_UPDATE", "DONE", "DONE", {**base_payload, "room_type": "HISTORICAL"}),
        "other-kind": ("ROOM_DELETE", "CLOSING", "PENDING", {"room_type": "IGNORED"}),
    }
    historical_digest = "f" * 64
    historical_snapshot = '{ "room": { "room_type": " imax " }, "sales_version": 1 }'
    with cinema_store.begin() as connection:
        insert_legacy_rooms(connection, [
            (None, False), ("\t\x1c\u3000", False), ("\r\n imax\t", False), ("\u00a0laser\u2009", False),
            ("LaSeR", False), (" PRIVATE ", True), ("\n" + "x" * 30 + "\u202f", False),
        ])
        insert_legacy_operations(connection, operations)
        connection.execute(text("""
            INSERT INTO showtimes (id, film_id, room_id, format_id, show_date, start_time, end_time)
            VALUES (1, 1, 1, 1, '2035-01-01', '18:00', '20:00')
        """))
        connection.execute(text("""
            INSERT INTO sales_publications (showtime_id, sales_version, digest, snapshot, acknowledged, created_at)
            VALUES (1, 1, :digest, CAST(:snapshot AS json), true, CURRENT_TIMESTAMP)
        """), {"digest": historical_digest, "snapshot": historical_snapshot})

    upgrade_room_types()

    with Session(cinema_store) as session:
        rooms = [session.get(CinemaRoom, room_id) for room_id in range(1, 8)]
        assert [room.room_type for room in rooms] == ["2D", "2D", "IMAX", "LASER", "LASER", "PRIVATE", "X" * 30]
        assert rooms[3].room_type_id == rooms[4].room_type_id
        assert rooms[5].deleted_at is not None

    with cinema_store.connect() as connection:
        codes = {row.code: (row.id, row.name) for row in connection.execute(text("SELECT id, code, name FROM room_types"))}
        assert set(codes) == {"2D", "3D", "IMAX", "4DX", "LASER", "PRIVATE", "DOLBY CINEMA", "X" * 30}
        assert all(code == name for code, (_, name) in codes.items())
        converted = {
            "closing": "DOLBY CINEMA", "draining": "LASER", "applying": "2D",
            "whitespace-only": "2D", "legacy-omission": "2D",
        }
        for row in connection.execute(text("SELECT id, payload::text AS payload, progress, phase, status FROM cinema_operations")):
            _, phase, status, original = operations[row.id]
            assert (row.phase, row.status, row.progress) == (phase, status, {"rooms": [1]})
            if row.id in converted:
                assert json.loads(row.payload) == {**base_payload, "room_type_id": codes[converted[row.id]][0]}
            else:
                assert row.payload == json.dumps(original)
        assert connection.execute(text("SELECT digest, snapshot::text, acknowledged FROM sales_publications")).one() == (
            historical_digest, historical_snapshot, True,
        )
        room_columns = {column["name"]: column for column in inspect(connection).get_columns("cinema_rooms")}
        assert "room_type" not in room_columns
        assert not room_columns["room_type_id"]["nullable"]
        assert any(index["name"] == "ix_cinema_rooms_room_type_id" for index in inspect(connection).get_indexes("cinema_rooms"))

    with pytest.raises(IntegrityError, match="uq_room_types_code_lower"):
        with cinema_store.begin() as connection:
            connection.execute(text("INSERT INTO room_types (code, name) VALUES ('imax', 'Duplicate')"))
    with pytest.raises(IntegrityError, match="cinema_rooms_room_type_id_fkey"):
        with cinema_store.begin() as connection:
            connection.execute(text("DELETE FROM room_types WHERE code = 'PRIVATE'"))
    with pytest.raises(IntegrityError, match="cinema_rooms_room_type_id_fkey"):
        with cinema_store.begin() as connection:
            connection.execute(text("UPDATE cinema_rooms SET room_type_id = 999999 WHERE id = 1"))


@pytest.mark.parametrize("cinema_store", ["cinema_005"], indirect=True)
@pytest.mark.parametrize("origin,row_id", [("cinema_rooms", "1"), ("cinema_operations", "too-long")])
def test_overlong_room_type_rolls_back_revision(cinema_store, origin, row_id):
    long_code = "x" * 31
    with cinema_store.begin() as connection:
        insert_legacy_rooms(connection, [(long_code if origin == "cinema_rooms" else None, False)])
        if origin == "cinema_operations":
            insert_legacy_operations(connection, {
                row_id: ("ROOM_UPDATE", "APPLYING", "RETRY", {"room_type": long_code}),
            })

    with pytest.raises(RuntimeError, match=f"{origin} row {row_id} has a normalized room type code longer than 30 characters"):
        upgrade_room_types()

    with cinema_store.connect() as connection:
        schema = connection.execute(text("SELECT current_schema()")).scalar_one()
        assert not inspect(connection).has_table("room_types", schema=schema)
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "cinema_005"
        assert connection.execute(text("SELECT room_type FROM cinema_rooms WHERE id = 1")).scalar_one() == (
            long_code if origin == "cinema_rooms" else None
        )
