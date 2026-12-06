"""Graph-lite concept relations.

Revision ID: 0003_graph_lite
Revises: 0002_pdf_rag
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect


revision = "0003_graph_lite"
down_revision = "0002_pdf_rag"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "concept_relations" in inspect(bind).get_table_names():
        return
    op.create_table(
        "concept_relations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("source_concept_id", sa.String(36), sa.ForeignKey("concepts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("target_concept_id", sa.String(36), sa.ForeignKey("concepts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("relation_type", sa.String(30), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False, server_default="0.5"),
        sa.Column("evidence_resource_id", sa.String(36), sa.ForeignKey("resources.id", ondelete="CASCADE"), nullable=False),
        sa.Column("evidence_content_unit_id", sa.String(36), sa.ForeignKey("content_units.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "source_concept_id", "target_concept_id", "relation_type", "evidence_resource_id",
            name="uq_concept_relation_evidence",
        ),
        sa.CheckConstraint(
            "relation_type IN ('prerequisite_of', 'part_of', 'related_to', 'similar_to')",
            name="ck_concept_relation_type",
        ),
        sa.CheckConstraint("source_concept_id <> target_concept_id", name="ck_concept_relation_distinct"),
        sa.CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_concept_relation_confidence"),
    )
    for column in ("source_concept_id", "target_concept_id", "relation_type", "evidence_resource_id", "evidence_content_unit_id"):
        op.create_index(f"ix_concept_relations_{column}", "concept_relations", [column])


def downgrade() -> None:
    if "concept_relations" in inspect(op.get_bind()).get_table_names():
        op.drop_table("concept_relations")
