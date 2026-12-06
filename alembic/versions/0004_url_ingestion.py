"""Unified URL resource ingestion.

Revision ID: 0004_url_ingestion
Revises: 0003_graph_lite
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision = "0004_url_ingestion"
down_revision = "0003_graph_lite"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("resources")}
    if "canonical_url" not in columns:
        op.add_column("resources", sa.Column("canonical_url", sa.String(2048), nullable=True))
    if "ingestion_attempts" not in columns:
        op.add_column("resources", sa.Column("ingestion_attempts", sa.Integer(), nullable=False, server_default="0"))
    if "last_ingestion_error" not in columns:
        op.add_column("resources", sa.Column("last_ingestion_error", sa.Text(), nullable=True))

    refreshed = inspect(bind)
    indexes = {index["name"] for index in refreshed.get_indexes("resources")}
    constraints = {constraint["name"] for constraint in refreshed.get_unique_constraints("resources")}
    if "ix_resources_canonical_url" not in indexes:
        op.create_index("ix_resources_canonical_url", "resources", ["canonical_url"])
    if "uq_resource_user_canonical_url" not in indexes | constraints:
        op.create_index(
            "uq_resource_user_canonical_url", "resources", ["user_id", "canonical_url"], unique=True,
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in inspect(bind).get_columns("resources")}
    indexes = {index["name"] for index in inspect(bind).get_indexes("resources")}
    if "uq_resource_user_canonical_url" in indexes:
        op.drop_index("uq_resource_user_canonical_url", table_name="resources")
    if "ix_resources_canonical_url" in indexes:
        op.drop_index("ix_resources_canonical_url", table_name="resources")
    for column in ("last_ingestion_error", "ingestion_attempts", "canonical_url"):
        if column in columns:
            op.drop_column("resources", column)
