"""Index current Cinema capacity and immutable Booking report filters separately."""
from alembic import op
from sqlalchemy import text

revision='reporting_084'
down_revision='reporting_083'
branch_labels=None
depends_on=None


def upgrade():
    for suffix in ('show_date','film_show_date','theater_show_date'):
        op.drop_index('ix_report_facts_config_'+suffix,table_name='report_facts')
    op.drop_index('ix_report_facts_booking_config_key',table_name='report_facts')
    day=text("(fact->'payload'->>'show_date') COLLATE \"C\"")
    for name,source,kind in (('config','cinema','config'),('booking','booking','booking')):
        condition=text(f"source = '{source}' AND kind = '{kind}' AND deleted IS FALSE")
        for suffix,columns in (('show_date',[day]),('film_show_date',[text("(fact->'payload'->>'film_id')"),day]),
                               ('theater_show_date',[text("(fact->'payload'->>'theater_id')"),day])):
            op.create_index(f'ix_report_facts_{name}_{suffix}','report_facts',columns,postgresql_where=condition)


def downgrade():
    raise RuntimeError('Reporting source contract changed; repair forward')
