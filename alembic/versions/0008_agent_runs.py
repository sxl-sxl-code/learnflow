"""Add isolated read-only agent run ledger; preserve quiz tables and user data."""
from alembic import op
import sqlalchemy as sa

revision = '0008_agent_runs'
down_revision = '0007_quiz_workflow'
branch_labels = depends_on = None


def upgrade():
    bind = op.get_bind()
    schema = bind.scalar(sa.text('SELECT current_schema()')) if bind.dialect.name == 'postgresql' else None
    if 'agent_runs' in sa.inspect(bind).get_table_names(schema=schema):
        return
    op.create_table('agent_runs',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('user_id', sa.String(36), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('request_id', sa.String(64), nullable=False),
        sa.Column('fingerprint', sa.String(64), nullable=False),
        sa.Column('trace_id', sa.String(36), nullable=False),
        sa.Column('status', sa.String(30), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('lease_until', sa.DateTime(timezone=True)),
        sa.Column('lease_token', sa.String(36)),
        sa.Column('telemetry', sa.JSON, nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('user_id', 'request_id', name='uq_agent_user_request'))
    op.create_index('ix_agent_runs_user_id', 'agent_runs', ['user_id'])
    op.create_index('ix_agent_runs_expires_at', 'agent_runs', ['expires_at'])


def downgrade():
    op.drop_table('agent_runs')
