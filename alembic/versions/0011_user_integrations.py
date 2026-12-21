"""Encrypted, account-scoped credentials for external services."""
from alembic import op
import sqlalchemy as sa

revision = "0011_user_integrations"
down_revision = "0010_graph_quality"
branch_labels = depends_on = None


def upgrade():
    # 0001 uses current Base.metadata on new databases.
    bind = op.get_bind()
    schema = bind.scalar(sa.text("SELECT current_schema()")) if bind.dialect.name == "postgresql" else None
    if "user_integrations" in sa.inspect(bind).get_table_names(schema=schema):
        return
    op.create_table(
        "user_integrations",
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("service", sa.String(16), primary_key=True),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("library_id", sa.String(16), nullable=True),
    )


def downgrade():
    op.drop_table("user_integrations")
