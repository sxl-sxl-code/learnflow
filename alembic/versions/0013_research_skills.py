"""Account-scoped research skill installations."""
from alembic import op
import sqlalchemy as sa

revision = "0013_research_skills"
down_revision = "0012_discovery_profiles"
branch_labels = depends_on = None


def upgrade():
    bind = op.get_bind()
    schema = bind.scalar(sa.text("SELECT current_schema()")) if bind.dialect.name == "postgresql" else None
    if sa.inspect(bind).has_table("research_skills", schema=schema):
        return
    op.create_table(
        "research_skills",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source", sa.String(1024), nullable=False),
        sa.Column("revision", sa.String(64), nullable=False),
        sa.Column("plan", sa.JSON(), nullable=False),
        sa.Column("files", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "source", name="uq_research_skill_source"),
    )
    op.create_index("ix_research_skills_user_id", "research_skills", ["user_id"])


def downgrade():
    op.drop_table("research_skills")
