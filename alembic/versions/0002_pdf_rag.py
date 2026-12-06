"""PDF ingestion and grounded retrieval.

Revision ID: 0002_pdf_rag
Revises: 0001_core_mvp
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision = "0002_pdf_rag"
down_revision = "0001_core_mvp"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    tables = set(inspector.get_table_names())
    if "content_unit_concepts" not in tables:
        op.create_table(
            "content_unit_concepts",
            sa.Column("content_unit_id", sa.String(36), sa.ForeignKey("content_units.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("concept_id", sa.String(36), sa.ForeignKey("concepts.id", ondelete="CASCADE"), primary_key=True),
        )

    question_columns = {column["name"] for column in inspector.get_columns("quiz_questions")}
    if "explanation" not in question_columns:
        op.add_column("quiz_questions", sa.Column("explanation", sa.Text(), nullable=False, server_default=""))
    if "grounding_sources" not in question_columns:
        op.add_column("quiz_questions", sa.Column("grounding_sources", sa.JSON(), nullable=False, server_default=sa.text("'[]'::json")))

    # 0001 uses current metadata on a fresh database. Since 0009, that can be a
    # dimensionless vector; its expression indexes are created by 0009 instead.
    if bind.dialect.name == "postgresql" and bind.scalar(sa.text(
        "SELECT atttypmod > 0 FROM pg_attribute WHERE attrelid='content_units'::regclass AND attname='embedding'"
    )):
        op.execute(
            "CREATE INDEX IF NOT EXISTS ix_content_units_embedding_hnsw "
            "ON content_units USING hnsw (embedding vector_cosine_ops)"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP INDEX IF EXISTS ix_content_units_embedding_hnsw")
    inspector = inspect(bind)
    question_columns = {column["name"] for column in inspector.get_columns("quiz_questions")}
    if "grounding_sources" in question_columns:
        op.drop_column("quiz_questions", "grounding_sources")
    if "explanation" in question_columns:
        op.drop_column("quiz_questions", "explanation")
    if "content_unit_concepts" in inspector.get_table_names():
        op.drop_table("content_unit_concepts")
