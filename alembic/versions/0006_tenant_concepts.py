"""Tenant-owned concepts for strict isolation.

Revision ID: 0006_tenant_concepts
Revises: 0005_production_auth
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect
import uuid


revision = "0006_tenant_concepts"
down_revision = "0005_production_auth"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("concepts")}
    if "user_id" not in columns:
        op.add_column("concepts", sa.Column("user_id", sa.String(36), nullable=True))
        op.create_foreign_key("fk_concepts_user_id", "concepts", "users", ["user_id"], ["id"], ondelete="CASCADE")
    constraints = {constraint["name"] for constraint in inspect(bind).get_unique_constraints("concepts")}
    if "uq_concept_normalized_name" in constraints:
        op.drop_constraint("uq_concept_normalized_name", "concepts", type_="unique")

    owners = bind.execute(sa.text(
        "SELECT DISTINCT rc.concept_id, r.user_id FROM resource_concepts rc "
        "JOIN resources r ON r.id = rc.resource_id ORDER BY rc.concept_id, r.user_id"
    )).all()
    grouped: dict[str, list[str]] = {}
    for concept_id, user_id in owners:
        grouped.setdefault(concept_id, []).append(user_id)
    for concept_id, user_ids in grouped.items():
        bind.execute(sa.text("UPDATE concepts SET user_id=:user_id WHERE id=:concept_id"), {
            "user_id": user_ids[0], "concept_id": concept_id,
        })
        for user_id in user_ids[1:]:
            new_id = str(uuid.uuid4())
            bind.execute(sa.text(
                "INSERT INTO concepts (id, user_id, name, normalized_name, description, importance, domain_hint, created_at, updated_at) "
                "SELECT :new_id, :user_id, name, normalized_name, description, importance, domain_hint, created_at, updated_at "
                "FROM concepts WHERE id=:concept_id"
            ), {"new_id": new_id, "user_id": user_id, "concept_id": concept_id})
            bind.execute(sa.text(
                "UPDATE resource_concepts SET concept_id=:new_id WHERE concept_id=:old_id AND resource_id IN "
                "(SELECT id FROM resources WHERE user_id=:user_id)"
            ), {"new_id": new_id, "old_id": concept_id, "user_id": user_id})
            bind.execute(sa.text(
                "UPDATE content_unit_concepts SET concept_id=:new_id WHERE concept_id=:old_id AND content_unit_id IN "
                "(SELECT cu.id FROM content_units cu JOIN resources r ON r.id=cu.resource_id WHERE r.user_id=:user_id)"
            ), {"new_id": new_id, "old_id": concept_id, "user_id": user_id})
            for table in ("mastery", "memories", "review_tasks"):
                bind.execute(sa.text(
                    f"UPDATE {table} SET concept_id=:new_id WHERE concept_id=:old_id AND user_id=:user_id"
                ), {"new_id": new_id, "old_id": concept_id, "user_id": user_id})
            bind.execute(sa.text(
                "UPDATE quiz_questions SET concept_id=:new_id WHERE concept_id=:old_id AND quiz_id IN "
                "(SELECT id FROM quizzes WHERE user_id=:user_id)"
            ), {"new_id": new_id, "old_id": concept_id, "user_id": user_id})
            bind.execute(sa.text(
                "UPDATE concept_relations SET source_concept_id=:new_id WHERE source_concept_id=:old_id "
                "AND evidence_resource_id IN (SELECT id FROM resources WHERE user_id=:user_id)"
            ), {"new_id": new_id, "old_id": concept_id, "user_id": user_id})
            bind.execute(sa.text(
                "UPDATE concept_relations SET target_concept_id=:new_id WHERE target_concept_id=:old_id "
                "AND evidence_resource_id IN (SELECT id FROM resources WHERE user_id=:user_id)"
            ), {"new_id": new_id, "old_id": concept_id, "user_id": user_id})
            bind.execute(sa.text(
                "INSERT INTO concept_domains (concept_id, domain_id) "
                "SELECT :new_id, domain_id FROM concept_domains WHERE concept_id=:old_id"
            ), {"new_id": new_id, "old_id": concept_id})
    op.execute(sa.text(
        "INSERT INTO users (id, display_name, email, password_hash, is_active, created_at, updated_at) "
        "SELECT 'legacy-system-user', 'Legacy migration owner', NULL, NULL, false, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP "
        "WHERE EXISTS (SELECT 1 FROM concepts WHERE user_id IS NULL) "
        "AND NOT EXISTS (SELECT 1 FROM users WHERE id = 'legacy-system-user')"
    ))
    op.execute(sa.text("UPDATE concepts SET user_id = 'legacy-system-user' WHERE user_id IS NULL"))
    if next(column for column in inspect(bind).get_columns("concepts") if column["name"] == "user_id")["nullable"]:
        op.alter_column("concepts", "user_id", nullable=False)
    indexes = {index["name"] for index in inspect(bind).get_indexes("concepts")}
    if "ix_concepts_user_id" not in indexes:
        op.create_index("ix_concepts_user_id", "concepts", ["user_id"])
    constraints = {constraint["name"] for constraint in inspect(bind).get_unique_constraints("concepts")}
    if "uq_concept_user_normalized_name" not in constraints:
        op.create_unique_constraint("uq_concept_user_normalized_name", "concepts", ["user_id", "normalized_name"])


def downgrade() -> None:
    op.drop_constraint("uq_concept_user_normalized_name", "concepts", type_="unique")
    op.create_unique_constraint("uq_concept_normalized_name", "concepts", ["normalized_name"])
    op.drop_index("ix_concepts_user_id", table_name="concepts")
    op.drop_constraint("fk_concepts_user_id", "concepts", type_="foreignkey")
    op.drop_column("concepts", "user_id")
