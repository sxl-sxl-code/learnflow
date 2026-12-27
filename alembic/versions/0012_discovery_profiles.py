"""Account-scoped research discovery preferences."""
from alembic import op
import sqlalchemy as sa

revision = "0012_discovery_profiles"
down_revision = "0011_user_integrations"
branch_labels = depends_on = None


def upgrade():
    bind = op.get_bind()
    schema = bind.scalar(sa.text("SELECT current_schema()")) if bind.dialect.name == "postgresql" else None
    if not sa.inspect(bind).has_table("discovery_profiles", schema=schema):
        op.create_table(
            "discovery_profiles",
            sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("preferences", sa.JSON(), nullable=False),
        )


def downgrade():
    op.drop_table("discovery_profiles")
