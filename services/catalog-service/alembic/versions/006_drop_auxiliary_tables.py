from alembic import op

revision = "catalog_006"
down_revision = "catalog_005"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_table("schedule_binding_closures")
    op.drop_table("schedule_bindings")
    op.drop_table("food_quotes")


def downgrade():
    raise RuntimeError("Dropped auxiliary tables; repair forward")
