"""Add quiz request deduplication and owned workflow runs; no user data rewrite."""
from alembic import op
import sqlalchemy as sa

revision = "0007_quiz_workflow"
down_revision = "0006_tenant_concepts"
branch_labels = depends_on = None


def upgrade():
    # 0001 historically calls current Base.metadata.create_all on a fresh install.
    inspector = sa.inspect(op.get_bind())
    if "generation_request_id" not in {c["name"] for c in inspector.get_columns("quizzes")}:
        op.add_column("quizzes", sa.Column("generation_request_id", sa.String(64), nullable=True))
    if "uq_quiz_generation_request" not in {c["name"] for c in sa.inspect(op.get_bind()).get_unique_constraints("quizzes")}:
        op.create_unique_constraint("uq_quiz_generation_request", "quizzes", ["user_id", "generation_request_id"])
    bind = op.get_bind()
    schema = bind.scalar(sa.text('SELECT current_schema()')) if bind.dialect.name == 'postgresql' else None
    if "workflow_runs" in sa.inspect(bind).get_table_names(schema=schema):
        return
    op.create_table("workflow_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("learning_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("resource_id", sa.String(36), sa.ForeignKey("resources.id", ondelete="CASCADE"), nullable=False),
        sa.Column("request_id", sa.String(64), nullable=False),
        sa.Column("thread_id", sa.String(160), unique=True, nullable=False),
        sa.Column("trace_id", sa.String(36), nullable=False),
        sa.Column("backend", sa.String(20), nullable=False),
        sa.Column("question_count", sa.Integer, nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("error_code", sa.String(80)),
        sa.Column("quiz_id", sa.String(36), sa.ForeignKey("quizzes.id", ondelete="SET NULL")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("lease_token", sa.String(36)),
        sa.Column("telemetry", sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "request_id", name="uq_workflow_user_request"),
    )
    op.create_index("ix_workflow_runs_user_id", "workflow_runs", ["user_id"])
    op.create_index("ix_workflow_runs_expires_at", "workflow_runs", ["expires_at"])


def downgrade():
    op.drop_table("workflow_runs")
    op.drop_constraint("uq_quiz_generation_request", "quizzes", type_="unique")
    op.drop_column("quizzes", "generation_request_id")
