"""Production authentication fields.

Revision ID: 0005_production_auth
Revises: 0004_url_ingestion
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision = "0005_production_auth"
down_revision = "0004_url_ingestion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("users")}
    if "email" not in columns:
        op.add_column("users", sa.Column("email", sa.String(320), nullable=True))
    if "password_hash" not in columns:
        op.add_column("users", sa.Column("password_hash", sa.String(512), nullable=True))
    if "is_active" not in columns:
        op.add_column("users", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()))
    if "last_login_at" not in columns:
        op.add_column("users", sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))
    indexes = {index["name"] for index in inspect(bind).get_indexes("users")}
    if "ix_users_email" not in indexes:
        op.create_index("ix_users_email", "users", ["email"], unique=True)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    indexes = {index["name"] for index in inspector.get_indexes("users")}
    if "ix_users_email" in indexes:
        op.drop_index("ix_users_email", table_name="users")
    columns = {column["name"] for column in inspect(bind).get_columns("users")}
    for column in ("last_login_at", "is_active", "password_hash", "email"):
        if column in columns:
            op.drop_column("users", column)
