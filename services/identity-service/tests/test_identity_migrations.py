import pytest
from alembic import command
from sqlalchemy import select
from sqlalchemy.orm import Session

from identity_service.models import Permission, Role, RolePermission
from identity_support import roles_with_permission


@pytest.mark.parametrize("preexisting_grant", [False, True])
def test_booking_management_grants_upgrade_and_downgrade(
    identity_schema, identity_alembic, preexisting_grant
):
    command.upgrade(identity_alembic, "identity_001")
    review_roles = {"STAFF", "MANAGER", "ADMIN", "REVIEWER"}
    with Session(identity_schema) as db, db.begin():
        roles = {
            code: Role(code=code, name=code)
            for code in ("USER", "REVIEWER", "MANAGER", "STAFF", "ADMIN")
        }
        review = Permission(code="reviews.moderate", name="reviews.moderate")
        db.add_all([*roles.values(), review])
        db.flush()
        db.add_all(
            RolePermission(role_id=roles[code].id, permission_id=review.id)
            for code in review_roles
        )
        if preexisting_grant:
            booking = Permission(code="bookings.manage", name="bookings.manage")
            db.add(booking)
            db.flush()
            db.add(RolePermission(role_id=roles["MANAGER"].id, permission_id=booking.id))

    command.upgrade(identity_alembic, "head")
    with Session(identity_schema) as db:
        booking_permission = select(Permission).where(Permission.code == "bookings.manage")
        booking = db.scalars(booking_permission).one()
        assert booking.name == "bookings.manage"
        assert roles_with_permission(db, "bookings.manage") == {"MANAGER", "ADMIN"}
        assert roles_with_permission(db, "reviews.moderate") == review_roles

    command.downgrade(identity_alembic, "identity_001")
    with Session(identity_schema) as db:
        assert db.scalar(booking_permission) is None
        assert roles_with_permission(db, "reviews.moderate") == review_roles
