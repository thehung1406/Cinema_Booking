"""Grant booking management to managers and administrators."""

from alembic import op

revision = "identity_002"
down_revision = "identity_001"
branch_labels = None
depends_on = None


def upgrade():
    # Bootstrap seeds permissions on a fresh store after upgrading to head.
    op.execute("""
        INSERT INTO permissions (code, name)
        SELECT 'bookings.manage', 'bookings.manage'
        WHERE EXISTS (SELECT 1 FROM roles)
        ON CONFLICT (code) DO NOTHING
    """)
    op.execute("""
        INSERT INTO role_permissions (role_id, permission_id)
        SELECT roles.id, permissions.id
        FROM roles CROSS JOIN permissions
        WHERE roles.code IN ('MANAGER', 'ADMIN') AND permissions.code = 'bookings.manage'
        ON CONFLICT (role_id, permission_id) DO NOTHING
    """)


def downgrade():
    op.execute("DELETE FROM permissions WHERE code = 'bookings.manage'")
