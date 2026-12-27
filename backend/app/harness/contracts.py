from typing import Literal, TypedDict
from pydantic import BaseModel, ConfigDict, Field

PROMPT_VERSION = 'tool-runtime-v1'


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class FunctionCall(StrictModel):
    name: str = Field(min_length=1, max_length=80)
    arguments: str = Field(max_length=8000)


class GoogleToolMetadata(StrictModel):
    thought_signature: str = Field(max_length=65536)


class ToolExtensions(StrictModel):
    google: GoogleToolMetadata


class ToolCall(StrictModel):
    # Required by Gemini when replaying a function call in the next turn.
    extra_content: ToolExtensions | None = None
    id: str = Field(min_length=1, max_length=120)
    type: Literal['function'] = 'function'
    function: FunctionCall


class AssistantMessage(BaseModel):
    model_config = ConfigDict(extra='ignore', strict=True)
    role: Literal['assistant'] = 'assistant'
    content: str | None = Field(default=None, max_length=16000)
    tool_calls: list[ToolCall] = Field(default_factory=list, max_length=16)


class FinalAnswer(StrictModel):
    answer: str = Field(min_length=1, max_length=8000)
    citations: list[str] = Field(max_length=50)
    insufficient_evidence: bool


class AgentState(TypedDict, total=False):
    run_id: str
    trace_id: str
    user_id: str
    task: str
    messages: list[dict]
    pending_tool_calls: list[dict]
    tool_results: list[dict]
    evidence: list[str]
    step_count: int
    tool_call_count: int
    token_usage: dict
    error_type: str | None
    termination_reason: str | None
    final: dict | None
