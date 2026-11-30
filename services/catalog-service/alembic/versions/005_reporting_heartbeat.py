from alembic import op
from cinema_platform.reporting_retention_v1 import add_source_indexes
from cinema_platform.reporting_v2 import upgrade_capture

revision = "catalog_005"
down_revision = "catalog_004"
branch_labels = None
depends_on = None


def upgrade():
    upgrade_capture(op)
    add_source_indexes(op)


def downgrade():
    raise RuntimeError("Retain report generations and revisions; repair forward")
