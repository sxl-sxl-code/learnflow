from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, CheckConstraint, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from pgvector.sqlalchemy import Vector

from app.db.base import Base


def new_id() -> str:
    return str(uuid.uuid4())


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow, onupdate=datetime.utcnow)


class User(Base, TimestampMixin):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    display_name: Mapped[str] = mapped_column(String(120), default="Learner")
    email: Mapped[str | None] = mapped_column(String(320), unique=True, index=True, nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(512), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class UserIntegration(Base):
    __tablename__ = "user_integrations"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    service: Mapped[str] = mapped_column(String(16), primary_key=True)
    ciphertext: Mapped[str] = mapped_column(Text)
    library_id: Mapped[str | None] = mapped_column(String(16))


class Domain(Base, TimestampMixin):
    __tablename__ = "domains"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("domains.id", ondelete="SET NULL"))
    description: Mapped[str] = mapped_column(Text, default="")
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    centroid_embedding: Mapped[list[float] | None] = mapped_column(Vector(), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active")


class Resource(Base, TimestampMixin):
    __tablename__ = "resources"
    __table_args__ = (UniqueConstraint("user_id", "canonical_url", name="uq_resource_user_canonical_url"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source_type: Mapped[str] = mapped_column(String(30), index=True)
    title: Mapped[str] = mapped_column(String(300))
    source_url: Mapped[str | None] = mapped_column(Text)
    canonical_url: Mapped[str | None] = mapped_column(String(2048), index=True)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    primary_domain_id: Mapped[str | None] = mapped_column(ForeignKey("domains.id", ondelete="SET NULL"))
    ingestion_status: Mapped[str] = mapped_column(String(30), default="completed")
    ingestion_attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_ingestion_error: Mapped[str | None] = mapped_column(Text)
    resource_metadata: Mapped[dict] = mapped_column("metadata", JSON, default=dict)


class ContentUnit(Base, TimestampMixin):
    __tablename__ = "content_units"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    resource_id: Mapped[str] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"), index=True)
    text: Mapped[str] = mapped_column(Text)
    unit_type: Mapped[str] = mapped_column(String(30), default="text")
    hierarchy: Mapped[list] = mapped_column(JSON, default=list)
    unit_metadata: Mapped[dict] = mapped_column("metadata", JSON, default=dict)
    # Vector space is checked per resource; dimensions are selected by model profile.
    embedding: Mapped[list[float] | None] = mapped_column(Vector(), nullable=True)


class Concept(Base, TimestampMixin):
    __tablename__ = "concepts"
    __table_args__ = (UniqueConstraint("user_id", "normalized_name", name="uq_concept_user_normalized_name"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    normalized_name: Mapped[str] = mapped_column(String(200), index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    importance: Mapped[float] = mapped_column(Float, default=1.0)
    domain_hint: Mapped[str | None] = mapped_column(String(100))
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    category: Mapped[str | None] = mapped_column(String(100))
    concept_type: Mapped[str | None] = mapped_column(String(50))


class ConceptAlias(Base):
    __tablename__ = "concept_aliases"
    __table_args__ = (UniqueConstraint("concept_id", "normalized_alias", name="uq_concept_alias"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    concept_id: Mapped[str] = mapped_column(ForeignKey("concepts.id", ondelete="CASCADE"), index=True)
    normalized_alias: Mapped[str] = mapped_column(String(200), index=True)


class ResourceConcept(Base):
    __tablename__ = "resource_concepts"
    resource_id: Mapped[str] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"), primary_key=True)
    concept_id: Mapped[str] = mapped_column(ForeignKey("concepts.id", ondelete="CASCADE"), primary_key=True)


class ContentUnitConcept(Base):
    __tablename__ = "content_unit_concepts"
    content_unit_id: Mapped[str] = mapped_column(ForeignKey("content_units.id", ondelete="CASCADE"), primary_key=True)
    concept_id: Mapped[str] = mapped_column(ForeignKey("concepts.id", ondelete="CASCADE"), primary_key=True)


class ConceptRelation(Base, TimestampMixin):
    __tablename__ = "concept_relations"
    __table_args__ = (
        UniqueConstraint(
            "source_concept_id", "target_concept_id", "relation_type",
            name="uq_concept_relation_pair",
        ),
        CheckConstraint(
            "relation_type IN ('prerequisite_of', 'part_of', 'is_a', 'applies_to', 'related_to', 'similar_to')",
            name="ck_concept_relation_type",
        ),
        CheckConstraint("source_concept_id <> target_concept_id", name="ck_concept_relation_distinct"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_concept_relation_confidence"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_concept_id: Mapped[str] = mapped_column(ForeignKey("concepts.id", ondelete="CASCADE"), index=True)
    target_concept_id: Mapped[str] = mapped_column(ForeignKey("concepts.id", ondelete="CASCADE"), index=True)
    relation_type: Mapped[str] = mapped_column(String(30), index=True)
    confidence: Mapped[float] = mapped_column(Float, default=0.5)
    # Compatibility pointers to one live source; all supporting sources live below.
    evidence_resource_id: Mapped[str | None] = mapped_column(ForeignKey("resources.id", ondelete="SET NULL"), index=True)
    evidence_content_unit_id: Mapped[str | None] = mapped_column(ForeignKey("content_units.id", ondelete="SET NULL"), index=True)
    extraction_method: Mapped[str] = mapped_column(String(30), default="legacy")
    reliability_score: Mapped[float] = mapped_column(Float, default=0.0)
    verification_status: Mapped[str] = mapped_column(String(30), default="legacy_unverified")


class ConceptRelationEvidence(Base):
    __tablename__ = "concept_relation_evidence"
    __table_args__ = (UniqueConstraint("relation_id", "content_unit_id", name="uq_relation_chunk_evidence"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    relation_id: Mapped[str] = mapped_column(ForeignKey("concept_relations.id", ondelete="CASCADE"), index=True)
    resource_id: Mapped[str] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"), index=True)
    content_unit_id: Mapped[str] = mapped_column(ForeignKey("content_units.id", ondelete="CASCADE"), index=True)
    evidence_text: Mapped[str] = mapped_column(Text, default="")
    extraction_method: Mapped[str] = mapped_column(String(30), default="legacy")
    model_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    semantic_support: Mapped[str] = mapped_column(String(30), default="not_assessed")
    extraction_version: Mapped[str] = mapped_column(String(50), default="graph-v2")
    fallback_reason: Mapped[str | None] = mapped_column(String(80))
    legacy_relation_id: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=datetime.utcnow)


class ResourceDomain(Base):
    __tablename__ = "resource_domains"
    resource_id: Mapped[str] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"), primary_key=True)
    domain_id: Mapped[str] = mapped_column(ForeignKey("domains.id", ondelete="CASCADE"), primary_key=True)


class ConceptDomain(Base):
    __tablename__ = "concept_domains"
    concept_id: Mapped[str] = mapped_column(ForeignKey("concepts.id", ondelete="CASCADE"), primary_key=True)
    domain_id: Mapped[str] = mapped_column(ForeignKey("domains.id", ondelete="CASCADE"), primary_key=True)


class LearningSession(Base, TimestampMixin):
    __tablename__ = "learning_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    resource_id: Mapped[str] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"))
    input_text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(30), default="ready_for_quiz")
    clarification_question: Mapped[str | None] = mapped_column(Text)


class LearningActivity(Base, TimestampMixin):
    __tablename__ = "learning_activities"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("learning_sessions.id", ondelete="CASCADE"), index=True)
    resource_id: Mapped[str] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"), index=True)
    activity_type: Mapped[str] = mapped_column(String(30), default="study")
    topic: Mapped[str | None] = mapped_column(String(200))
    activity_metadata: Mapped[dict] = mapped_column("metadata", JSON, default=dict)


class Mastery(Base, TimestampMixin):
    __tablename__ = "mastery"
    __table_args__ = (UniqueConstraint("user_id", "concept_id", name="uq_mastery_user_concept"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    concept_id: Mapped[str] = mapped_column(ForeignKey("concepts.id", ondelete="CASCADE"), index=True)
    mastery_score: Mapped[float] = mapped_column(Float, default=0.1)
    level: Mapped[int] = mapped_column(Integer, default=1)
    confidence: Mapped[float] = mapped_column(Float, default=0.2)
    correct_count: Mapped[int] = mapped_column(Integer, default=0)
    incorrect_count: Mapped[int] = mapped_column(Integer, default=0)
    misconceptions: Mapped[list] = mapped_column(JSON, default=list)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Memory(Base, TimestampMixin):
    __tablename__ = "memories"
    __table_args__ = (UniqueConstraint("user_id", "concept_id", "scope_type", name="uq_memory_scope"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    scope_type: Mapped[str] = mapped_column(String(20), default="concept")
    domain_id: Mapped[str | None] = mapped_column(ForeignKey("domains.id", ondelete="SET NULL"))
    concept_id: Mapped[str | None] = mapped_column(ForeignKey("concepts.id", ondelete="CASCADE"), index=True)
    summary: Mapped[str] = mapped_column(Text)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)


class Quiz(Base, TimestampMixin):
    __tablename__ = "quizzes"
    __table_args__ = (UniqueConstraint("user_id", "generation_request_id", name="uq_quiz_generation_request"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("learning_sessions.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="open")
    generation_request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class WorkflowRun(Base, TimestampMixin):
    __tablename__ = "workflow_runs"
    __table_args__ = (UniqueConstraint("user_id", "request_id", name="uq_workflow_user_request"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("learning_sessions.id", ondelete="CASCADE"))
    resource_id: Mapped[str] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"))
    request_id: Mapped[str] = mapped_column(String(64))
    thread_id: Mapped[str] = mapped_column(String(160), unique=True)
    trace_id: Mapped[str] = mapped_column(String(36))
    backend: Mapped[str] = mapped_column(String(20))
    question_count: Mapped[int] = mapped_column(Integer)
    config_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(30), default="pending")
    error_code: Mapped[str | None] = mapped_column(String(80), nullable=True)
    quiz_id: Mapped[str | None] = mapped_column(ForeignKey("quizzes.id", ondelete="SET NULL"), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(36), nullable=True)
    telemetry: Mapped[dict] = mapped_column(JSON, default=dict)


class QuizQuestion(Base, TimestampMixin):
    __tablename__ = "quiz_questions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    quiz_id: Mapped[str] = mapped_column(ForeignKey("quizzes.id", ondelete="CASCADE"), index=True)
    concept_id: Mapped[str] = mapped_column(ForeignKey("concepts.id", ondelete="CASCADE"), index=True)
    question_type: Mapped[str] = mapped_column(String(30))
    prompt: Mapped[str] = mapped_column(Text)
    reference_answer: Mapped[str] = mapped_column(Text)
    explanation: Mapped[str] = mapped_column(Text, default="")
    grounding_sources: Mapped[list] = mapped_column(JSON, default=list)
    key_points: Mapped[list] = mapped_column(JSON, default=list)
    difficulty: Mapped[float] = mapped_column(Float, default=0.5)


class QuizAttempt(Base, TimestampMixin):
    __tablename__ = "quiz_attempts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    quiz_id: Mapped[str] = mapped_column(ForeignKey("quizzes.id", ondelete="CASCADE"), index=True)
    question_id: Mapped[str] = mapped_column(ForeignKey("quiz_questions.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    answer: Mapped[str] = mapped_column(Text)
    correctness: Mapped[float] = mapped_column(Float)
    completeness: Mapped[float] = mapped_column(Float)
    reasoning_quality: Mapped[float] = mapped_column(Float)
    covered_points: Mapped[list] = mapped_column(JSON, default=list)
    missing_points: Mapped[list] = mapped_column(JSON, default=list)
    misconceptions: Mapped[list] = mapped_column(JSON, default=list)
    recommended_mastery_delta: Mapped[float] = mapped_column(Float, default=0.0)


class ReviewTask(Base, TimestampMixin):
    __tablename__ = "review_tasks"
    __table_args__ = (UniqueConstraint("user_id", "concept_id", "status", name="uq_open_review"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    concept_id: Mapped[str] = mapped_column(ForeignKey("concepts.id", ondelete="CASCADE"), index=True)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    priority: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    completed: Mapped[bool] = mapped_column(Boolean, default=False)


class AgentRun(Base, TimestampMixin):
    """Owned run ledger; payloads live only in the access-controlled checkpoint store."""
    __tablename__ = 'agent_runs'
    __table_args__ = (UniqueConstraint('user_id', 'request_id', name='uq_agent_user_request'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), index=True)
    request_id: Mapped[str] = mapped_column(String(64))
    fingerprint: Mapped[str] = mapped_column(String(64))
    trace_id: Mapped[str] = mapped_column(String(36), default=new_id)
    status: Mapped[str] = mapped_column(String(30), default='pending')
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[str | None] = mapped_column(String(36))
    telemetry: Mapped[dict] = mapped_column(JSON, default=dict)


class DiscoveryProfile(Base):
    __tablename__ = "discovery_profiles"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    preferences: Mapped[dict] = mapped_column(JSON, default=dict)


class ResearchSkill(Base, TimestampMixin):
    __tablename__ = "research_skills"
    __table_args__ = (UniqueConstraint("user_id", "source", name="uq_research_skill_source"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source: Mapped[str] = mapped_column(String(1024))
    revision: Mapped[str] = mapped_column(String(64))
    plan: Mapped[dict] = mapped_column(JSON)
    files: Mapped[dict] = mapped_column(JSON)
