"""Store live room types by reference and retain published sales history."""

from alembic import op
import sqlalchemy as sa

from cinema_service.legacy_room_types import STRIP_WHITESPACE_SQL

revision = "cinema_006"
down_revision = "cinema_005"
branch_labels = None
depends_on = None


ROOM_CODES = f"""
    SELECT id, COALESCE(NULLIF(UPPER(BTRIM(room_type, {STRIP_WHITESPACE_SQL})), ''), '2D') AS code
    FROM cinema_rooms
"""

OPERATION_CODES = f"""
    SELECT id, COALESCE(NULLIF(UPPER(BTRIM(payload->>'room_type', {STRIP_WHITESPACE_SQL})), ''), '2D') AS code
    FROM cinema_operations
    WHERE kind = 'ROOM_UPDATE'
      AND phase IN ('CLOSING', 'DRAINING', 'APPLYING')
      AND status IN ('PENDING', 'WAITING', 'RETRY')
      AND json_typeof(payload) = 'object'
      AND payload->'room_type_id' IS NULL
"""


def upgrade():
    op.create_table(
        "room_types",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("code", sa.String(30), nullable=False),
        sa.Column("name", sa.String(50), nullable=False),
    )
    op.create_index("uq_room_types_code_lower", "room_types", [sa.text("LOWER(code)")], unique=True)
    op.add_column("cinema_rooms", sa.Column("room_type_id", sa.Integer()))
    op.execute("LOCK TABLE cinema_operations IN SHARE ROW EXCLUSIVE MODE")

    connection = op.get_bind()
    for label, query in (("cinema_rooms", ROOM_CODES), ("cinema_operations", OPERATION_CODES)):
        invalid_id = connection.execute(sa.text(f"""
            SELECT id FROM ({query}) AS legacy
            WHERE CHAR_LENGTH(code) > 30
            ORDER BY id LIMIT 1
        """)).scalar()
        if invalid_id is not None:
            raise RuntimeError(f"{label} row {invalid_id} has a normalized room type code longer than 30 characters")

    op.execute("INSERT INTO room_types (code, name) VALUES ('2D', '2D'), ('3D', '3D'), ('IMAX', 'IMAX'), ('4DX', '4DX')")
    op.execute(f"""
        INSERT INTO room_types (code, name)
        SELECT code, code FROM (
            SELECT code FROM ({ROOM_CODES}) AS room_codes
            UNION
            SELECT code FROM ({OPERATION_CODES}) AS operation_codes
        ) AS legacy
        ORDER BY code
        ON CONFLICT (LOWER(code)) DO NOTHING
    """)
    op.execute(f"""
        UPDATE cinema_rooms AS room
        SET room_type_id = room_types.id
        FROM ({ROOM_CODES}) AS legacy
        JOIN room_types ON LOWER(room_types.code) = LOWER(legacy.code)
        WHERE room.id = legacy.id
    """)
    op.execute(f"""
        UPDATE cinema_operations AS operation
        SET payload = ((operation.payload::jsonb - 'room_type')
            || jsonb_build_object('room_type_id', room_types.id))::json
        FROM ({OPERATION_CODES}) AS legacy
        JOIN room_types ON LOWER(room_types.code) = LOWER(legacy.code)
        WHERE operation.id = legacy.id
    """)

    op.alter_column("cinema_rooms", "room_type_id", nullable=False)
    op.create_foreign_key(
        "cinema_rooms_room_type_id_fkey", "cinema_rooms", "room_types",
        ["room_type_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_index("ix_cinema_rooms_room_type_id", "cinema_rooms", ["room_type_id"])
    op.drop_column("cinema_rooms", "room_type")


def downgrade():
    raise RuntimeError("Room type references and pending operations require reconciliation; repair forward")
