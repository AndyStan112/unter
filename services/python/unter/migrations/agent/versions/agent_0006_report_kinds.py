"""Report kinds: the zone report and the rider report each get a schedule row and a settings row.

The existing rows keep id 1 and become kind 'zones'; the rider rows have id 2. As with id 1, the
application inserts the riders schedule row at start-up (agent.initialize), disabled, because its
next_at is computed from the cron. Runs and reports record their kind; existing ones are zone runs.
"""
from alembic import op
import sqlalchemy as sa

revision = 'agent_0006'
down_revision = 'agent_0005'
branch_labels = None
depends_on = None

ROWS = "(id = 1 AND kind = 'zones') OR (id = 2 AND kind = 'riders')"
KINDS = "kind IN ('zones','riders')"


def add_kind(table):
    # The server default fills existing rows; new rows must name their kind.
    op.add_column(table, sa.Column('kind', sa.Text, nullable=False, server_default='zones'))
    op.alter_column(table, 'kind', server_default=None)


def upgrade():
    for table in ('schedule', 'report_settings'):
        add_kind(table)
        op.drop_constraint(f'{table}_id_check', table, type_='check')
        op.create_check_constraint(f'{table}_id_check', table, ROWS)
        op.create_unique_constraint(f'{table}_kind_key', table, ['kind'])
    op.add_column('report_settings', sa.Column('window_days', sa.Integer, nullable=False, server_default='7'))
    op.create_check_constraint('report_settings_window_days_check', 'report_settings', 'window_days BETWEEN 1 AND 93')
    op.execute("INSERT INTO report_settings (id, kind) VALUES (2, 'riders') ON CONFLICT DO NOTHING")
    for table in ('runs', 'reports'):
        op.add_column(table, sa.Column('kind', sa.Text, nullable=False, server_default='zones'))
        op.create_check_constraint(f'{table}_kind_check', table, KINDS)
    op.create_index('reports_kind_created_at', 'reports', ['kind', sa.text('created_at DESC')])


def downgrade():
    # The previous version only knows zone reports: rider reports and their bookkeeping are removed,
    # rider runs stay in the history as plain runs.
    rider_reports = "SELECT id FROM reports WHERE kind = 'riders'"
    op.execute(f'DELETE FROM report_deliveries WHERE report_id IN ({rider_reports})')
    op.execute(f'DELETE FROM report_decisions WHERE report_id IN ({rider_reports})')
    op.execute("DELETE FROM reports WHERE kind = 'riders'")
    op.drop_index('reports_kind_created_at', 'reports')
    for table in ('runs', 'reports'):
        op.drop_constraint(f'{table}_kind_check', table, type_='check')
        op.drop_column(table, 'kind')
    op.drop_constraint('report_settings_window_days_check', 'report_settings', type_='check')
    op.drop_column('report_settings', 'window_days')
    for table in ('schedule', 'report_settings'):
        op.execute(f"DELETE FROM {table} WHERE kind = 'riders'")
        op.drop_constraint(f'{table}_kind_key', table, type_='unique')
        op.drop_constraint(f'{table}_id_check', table, type_='check')
        op.create_check_constraint(f'{table}_id_check', table, 'id = 1')
        op.drop_column(table, 'kind')
