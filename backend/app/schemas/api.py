from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


SourceType = Literal["text", "markdown", "pdf", "web", "github", "bilibili", "youtube", "leetcode"]
ConceptRelationType = Literal["prerequisite_of", "part_of", "is_a", "applies_to", "related_to", "similar_to"]


class LearningSessionCreate(BaseModel):
    user_id: str | None = None
    display_name: str = "Learner"
    title: str = Field(default="Learning note", max_length=300)
    content: str = Field(min_length=5)
    source_type: SourceType = "text"
    source_url: str | None = None
    metadata: dict = Field(default_factory=dict)


class ConceptView(BaseModel):
    id: str
    name: str
    description: str

    model_config = ConfigDict(from_attributes=True)


class LearningSessionView(BaseModel):
    id: str
    user_id: str
    resource_id: str
    status: str
    clarification_question: str | None
    concepts: list[ConceptView]


class ResourceCreate(BaseModel):
    user_id: str
    title: str = Field(max_length=300)
    content: str = Field(min_length=1)
    source_type: SourceType = "text"
    source_url: str | None = None
    metadata: dict = Field(default_factory=dict)


class URLResourceCreate(BaseModel):
    user_id: str | None = None
    display_name: str = "Learner"
    url: str = Field(min_length=8, max_length=2048)
    title: str | None = Field(default=None, max_length=300)
    mode: Literal["tutorial", "deep_dive"] = "tutorial"


class ResourceView(BaseModel):
    id: str
    user_id: str
    source_type: str
    title: str
    source_url: str | None
    canonical_url: str | None
    ingestion_status: str
    ingestion_attempts: int
    last_ingestion_error: str | None
    metadata: dict = Field(default_factory=dict, validation_alias="resource_metadata")

    model_config = ConfigDict(from_attributes=True)


class QuizGenerate(BaseModel):
    user_id: str
    session_id: str
    question_count: int = Field(default=3, ge=3, le=5)


class QuestionView(BaseModel):
    id: str
    concept_id: str
    question_type: str
    prompt: str
    difficulty: float

    model_config = ConfigDict(from_attributes=True)


class QuizView(BaseModel):
    id: str
    session_id: str
    status: str
    questions: list[QuestionView]


class AnswerInput(BaseModel):
    question_id: str
    answer: str = Field(min_length=1)


class QuizSubmit(BaseModel):
    user_id: str
    answers: list[AnswerInput] = Field(min_length=1)


class SourceCitation(BaseModel):
    resource_id: str
    resource_title: str
    source_url: str | None = None
    content_unit_id: str
    page: int | None = None
    page_end: int | None = None
    section: str | None = None
    repo: str | None = None
    path: str | None = None
    language: str | None = None
    symbol: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    commit_sha: str | None = None
    snippet: str


class EvaluationView(BaseModel):
    question_id: str
    reference_answer: str
    explanation: str
    sources: list[SourceCitation]
    correctness: float
    completeness: float
    reasoning_quality: float
    covered_points: list[str]
    missing_points: list[str]
    misconceptions: list[str]
    old_mastery: float
    new_mastery: float


class QuizResultView(BaseModel):
    quiz_id: str
    average_score: float
    evaluations: list[EvaluationView]
    review_tasks_created: int


class MasteryView(BaseModel):
    concept_id: str
    concept_name: str
    mastery_score: float
    level: int
    confidence: float
    correct_count: int
    incorrect_count: int
    misconceptions: list[str]
    last_reviewed_at: datetime | None


class MemoryView(BaseModel):
    id: str
    scope_type: str
    concept_id: str | None
    concept_name: str | None
    summary: str
    evidence: dict
    updated_at: datetime


class ReviewView(BaseModel):
    id: str
    concept_id: str
    concept_name: str
    due_at: datetime
    priority: float
    reason: str
    status: str


class HealthView(BaseModel):
    status: str
    database: str
    redis: str
    object_storage: str = "unknown"
    environment: str = "development"
    version: str = "0.1.0"
    llm_provider: str
    llm_configured: bool


class ResourceLearningSessionCreate(BaseModel):
    user_id: str


class RetrievalSearch(BaseModel):
    user_id: str
    session_id: str
    query: str = Field(min_length=2)
    top_k: int = Field(default=5, ge=1, le=10)


class RetrievalHitView(SourceCitation):
    score: float


class GraphNeighborView(BaseModel):
    concept_id: str
    concept_name: str
    relation_type: ConceptRelationType
    confidence: float


class ConceptGraphNodeView(BaseModel):
    canonical_name: str | None = None
    normalized_name: str | None = None
    aliases: list[str] = Field(default_factory=list)
    category: str | None = None
    concept_type: str | None = None
    id: str
    name: str
    description: str
    mastery_score: float
    confidence: float
    weakness: bool
    weakness_reasons: list[str]
    prerequisites: list[GraphNeighborView]
    prerequisite_for: list[GraphNeighborView]
    related_concepts: list[GraphNeighborView]
    source_evidence: list[SourceCitation]


class RelationEvidenceView(SourceCitation):
    evidence_text: str = ''
    extraction_method: str = 'legacy'
    model_confidence: float | None = None
    semantic_support: str = 'not_assessed'
    extraction_version: str = 'legacy'
    fallback_reason: str | None = None


class ConceptGraphEdgeView(BaseModel):
    id: str
    source_concept_id: str
    target_concept_id: str
    relation_type: ConceptRelationType
    confidence: float
    evidence: SourceCitation
    evidence_items: list[RelationEvidenceView] = Field(default_factory=list)
    evidence_count: int = 1
    independent_source_count: int = 1
    reliability_score: float = 0
    verification_status: str = 'legacy_unverified'
    extraction_method: str = 'legacy'


class ConceptGraphView(BaseModel):
    nodes: list[ConceptGraphNodeView]
    edges: list[ConceptGraphEdgeView]
class AuthRegister(BaseModel):
    email: str = Field(min_length=5, max_length=320)
    password: str = Field(min_length=8, max_length=128)
    display_name: str = Field(default="Learner", min_length=1, max_length=120)


class AuthLogin(BaseModel):
    email: str = Field(min_length=5, max_length=320)
    password: str = Field(min_length=1, max_length=128)


class AuthTokenView(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user_id: str
    email: str
    display_name: str


class AuthUserView(BaseModel):
    user_id: str
    email: str
    display_name: str
