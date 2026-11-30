"""Add a dedicated payment reconciliation permission."""

from alembic import op


revision = "identity_003"
down_revision = "identity_002"
branch_labels = None
depends_on = None


def upgrade():
    # Fresh stores get their permission catalog from the first-admin bootstrap.
    op.execute("""
        INSERT INTO permissions (code, name)
        SELECT 'payments.reconcile', 'payments.reconcile'
        WHERE EXISTS (SELECT 1 FROM roles)
        ON CONFLICT (code) DO NOTHING
    """)
    # Preserve access for built-in admins who could already reconcile payments.
    op.execute("""
        INSERT INTO role_permissions (role_id, permission_id)
        SELECT roles.id, reconciliation.id
        FROM roles
        JOIN role_permissions AS report_grant ON report_grant.role_id = roles.id
        JOIN permissions AS report ON report.id = report_grant.permission_id
        CROSS JOIN permissions AS reconciliation
        WHERE roles.code = 'ADMIN'
          AND report.code = 'reports.view'
          AND reconciliation.code = 'payments.reconcile'
        ON CONFLICT (role_id, permission_id) DO NOTHING
    """)


def downgrade():
    """Keep the permission and explicit role assignments across a downgrade."""
