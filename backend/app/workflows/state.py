from typing import Literal, TypedDict
from pydantic import BaseModel, ConfigDict, Field, field_validator

PROMPT_VERSION = "grounded-quiz-v1"


class LearningAgentState(TypedDict, total=False):
    user_id: str
    session_id: str
    resource_id: str
    request_id: str
    thread_id: str
    trace_id: str
    question_count: int
    selected_concepts: list[dict]
    retrieved_evidence: list[dict]
    generated_questions: list[dict]
    validation_passed: bool
    validation_errors: list[str]
    retry_count: int
    max_retries: int
    generation_mode: str
    question_modes: list[str]
    status: str
    error_code: str | None
    token_usage: dict
    quiz_id: str
    support_verification: str
    retry_reasons: list[str]


class QuestionContent(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    question_type: Literal["recall", "understanding", "application", "contrast", "reasoning"]
    prompt: str = Field(min_length=5, max_length=4000)
    reference_answer: str = Field(min_length=1, max_length=8000)
    explanation: str = Field(min_length=1, max_length=4000)
    key_points: list[str] = Field(min_length=1, max_length=12)
    difficulty: float = Field(ge=0, le=1, allow_inf_nan=False)

    @field_validator("key_points")
    @classmethod
    def nonempty_items(cls, items):
        if any(not item.strip() for item in items):
            raise ValueError("empty items")
        return items


class GeneratedQuestion(QuestionContent):
    grounding_source_ids: list[str] = Field(min_length=1, max_length=4)

    @field_validator("grounding_source_ids")
    @classmethod
    def valid_ids(cls, items):
        if any(not item.strip() for item in items):
            raise ValueError("empty source id")
        return items
