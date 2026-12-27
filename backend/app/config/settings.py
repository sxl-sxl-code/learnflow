from functools import lru_cache

from pydantic import Field, model_validator
from typing import Literal
from pydantic_settings import BaseSettings, SettingsConfigDict
from app.llm.endpoints import OFFICIAL, PROVIDERS
from app.config.embedding_profiles import load_embedding_profile


class Settings(BaseSettings):
    app_name: str = "LearnFlow"
    app_env: str = "development"
    api_prefix: str = "/api/v1"
    database_url: str = "postgresql+psycopg://learnflow:learnflow@localhost:5433/learnflow"
    redis_url: str = "redis://localhost:6379/0"
    llm_provider: str = "deepseek"
    llm_custom_base_urls: list[str] = []
    openai_api_key: str | None = Field(None, repr=False, exclude=True)
    anthropic_api_key: str | None = Field(None, repr=False, exclude=True)
    gemini_api_key: str | None = Field(None, repr=False, exclude=True)
    custom_api_key: str | None = Field(None, repr=False, exclude=True)
    openai_model: str = "gpt-5.4-mini"
    anthropic_model: str = "claude-sonnet-4-6"
    gemini_model: str = "gemini-3.5-flash-lite"
    custom_model: str = ""
    custom_base_url: str = ""
    integration_encryption_key: str | None = Field(default=None, repr=False, exclude=True)
    deepseek_api_key: str | None = Field(default=None, repr=False)
    openalex_api_key: str | None = Field(default=None, repr=False)
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-v4-flash"
    llm_timeout_seconds: float = 60.0
    agent_enabled: bool = False
    agent_runtime_backend: Literal["legacy", "harness"] = "harness"
    mcp_enabled: bool = False
    mcp_config_path: str = "configs/mcp/servers.local.json"
    agent_max_tool_calls: int = Field(default=20, ge=0, le=30)
    agent_max_llm_requests: int = Field(default=16, ge=0, le=40)
    agent_max_tokens: int = Field(default=256000, ge=0)
    agent_output_tokens: int = Field(default=2048, ge=64, le=4096)
    agent_json_mode: bool = True
    agent_max_seconds: float = Field(default=180, gt=0, le=600)
    agent_tool_timeout_seconds: float = Field(default=10, gt=0, le=60)
    agent_max_retries: int = Field(default=1, ge=0, le=2)
    agent_min_retrieval_score: float = Field(default=0, ge=-1, le=1)
    graph_max_concepts: int = Field(default=8, ge=1, le=32)
    graph_max_relations: int = Field(default=32, ge=1, le=100)
    graph_semantic_candidate_limit: int = Field(default=128, ge=1, le=1000)
    graph_semantic_top_k: int = Field(default=3, ge=1, le=10)
    graph_semantic_threshold: float = Field(default=0.85, ge=0, le=1)
    graph_disambiguation_enabled: bool = True
    graph_extraction_attempts: int = Field(default=2, ge=1, le=3)
    graph_source_scores: dict[str, float] = {"llm_extracted": 0.70, "rule_based": 0.72, "cooccurrence": 0.25, "legacy": 0.35}
    graph_independent_source_bonus: float = Field(default=0.04, ge=0, le=0.1)
    graph_reliability_cap: float = Field(default=0.90, ge=0, le=1)
    learning_workflow_backend: Literal["legacy", "langgraph"] = "legacy"
    workflow_checkpointer: Literal["memory", "postgres"] = "memory"
    workflow_checkpoint_url: str | None = None
    workflow_checkpoint_ttl_hours: int = Field(default=168, ge=1)
    workflow_max_retries: int = Field(default=1, ge=0, le=2)
    workflow_max_llm_requests: int = Field(default=10, ge=0, le=30)
    workflow_max_seconds: float = Field(default=180, gt=0, le=1800)
    workflow_lease_grace_seconds: float = Field(default=60, ge=0, le=300)
    workflow_max_tokens: int = Field(default=64000, ge=0)
    workflow_output_tokens: int = Field(default=1024, ge=64, le=4096)
    workflow_max_cost: float | None = Field(default=None, ge=0)
    workflow_input_cost_per_million: float | None = Field(default=None, ge=0)
    workflow_output_cost_per_million: float | None = Field(default=None, ge=0)
    workflow_evidence_policy: Literal["abstain", "legacy_fulltext"] = "legacy_fulltext"
    workflow_min_evidence_chars: int = Field(default=20, ge=1)
    workflow_semantic_verifier: Literal["manual", "extractive"] = "manual"
    auto_create_tables: bool = True
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]
    embedding_profile: str = 'hashing'
    embedding_provider: Literal["hashing", "openai-compatible", "sentence-transformers"] | None = None
    embedding_dimensions: int | None = Field(default=None, ge=1, le=2000)
    embedding_model: str | None = None
    embedding_base_url: str | None = None
    embedding_api_key: str | None = Field(default=None, repr=False)
    embedding_batch_size: int = Field(default=16, ge=1, le=256)
    embedding_timeout_seconds: float = Field(default=60, gt=0)
    embedding_query_prefix: str | None = None
    embedding_send_dimensions: bool = False
    embedding_trust_remote_code: bool = False
    embedding_device: str = 'cpu'
    embedding_revision: str | None = None
    embedding_local_files_only: bool = False
    embedding_cache_dir: str | None = None
    embedding_max_length: int = Field(default=1024, ge=16, le=32768)
    pdf_chunk_size: int = 1200
    pdf_chunk_overlap: int = 160
    max_pdf_size_mb: int = 20
    web_request_timeout_seconds: float = 20.0
    web_max_response_mb: int = 5
    web_max_retries: int = 3
    web_retry_backoff_seconds: float = 0.5
    web_chunk_size: int = 1400
    web_chunk_overlap: int = 160
    browser_render_timeout_ms: int = 30000
    web_ssrf_allowed_hosts: list[str] = []
    github_token: str | None = Field(default=None, repr=False)
    github_request_timeout_seconds: float = 30.0
    github_max_files: int = 500
    github_max_file_size_kb: int = 512
    github_max_repo_size_mb: int = 200
    github_markdown_chunk_size: int = 1600
    github_code_chunk_lines: int = 160
    auth_secret_key: str = "development-only-change-me"
    auth_issuer: str = "learnflow"
    auth_token_expire_minutes: int = 1440
    rate_limit_enabled: bool = True
    rate_limit_requests: int = 120
    rate_limit_window_seconds: int = 60
    rate_limit_fail_open: bool = True
    object_storage_backend: str = "local"
    object_storage_local_path: str = "./data/objects"
    object_storage_bucket: str = "learnflow"
    object_storage_endpoint_url: str | None = None
    object_storage_access_key: str | None = None
    object_storage_secret_key: str | None = None
    object_storage_region: str = "us-east-1"
    job_backend: str = "background"
    job_queue_name: str = "learnflow:ingestion"
    log_level: str = "INFO"
    log_json: bool = True
    agent_log_path: str | None = 'logs/agent.jsonl'
    trusted_hosts: list[str] = ["localhost", "127.0.0.1", "testserver"]
    database_pool_size: int = 10
    database_max_overflow: int = 20

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @property
    def llm_model(self) -> str:
        return getattr(self, f"{self.llm_provider}_model") if self.llm_provider in PROVIDERS else ""

    @property
    def llm_base_url(self) -> str:
        if self.llm_provider == "deepseek":
            return self.deepseek_base_url
        if self.llm_provider == "custom":
            return self.custom_base_url
        return OFFICIAL.get(self.llm_provider, "")

    @property
    def llm_api_key(self) -> str | None:
        if self.llm_provider in PROVIDERS:
            return getattr(self, f"{self.llm_provider}_api_key")
        return None

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key and self.llm_model and self.llm_base_url)

    @model_validator(mode="after")
    def validate_production(self) -> "Settings":
        profile = load_embedding_profile(self.embedding_profile)
        for name in ('provider', 'model', 'dimensions', 'query_prefix'):
            field = 'embedding_' + name
            if getattr(self, field) is None:
                setattr(self, field, getattr(profile, name))
        if self.app_env == "production":
            if self.agent_enabled and self.workflow_checkpointer != "postgres":
                raise ValueError("production Agent requires the postgres checkpointer")
            if self.learning_workflow_backend == "langgraph" and self.workflow_checkpointer != "postgres":
                raise ValueError("production LangGraph requires the postgres checkpointer")
            if self.auth_secret_key == "development-only-change-me" or len(self.auth_secret_key) < 32:
                raise ValueError("AUTH_SECRET_KEY must contain at least 32 characters in production")
            if self.auto_create_tables:
                raise ValueError("AUTO_CREATE_TABLES must be false in production; run Alembic migrations separately")
            if self.rate_limit_fail_open:
                raise ValueError("RATE_LIMIT_FAIL_OPEN must be false in production")
            if "*" in self.cors_origins or "*" in self.trusted_hosts:
                raise ValueError("wildcard CORS/TRUSTED_HOSTS are not allowed in production")
            if self.job_backend != "redis":
                raise ValueError("JOB_BACKEND must be redis in production")
        if self.object_storage_backend not in {"local", "s3"}:
            raise ValueError("OBJECT_STORAGE_BACKEND must be local or s3")
        if self.job_backend not in {"background", "redis"}:
            raise ValueError("JOB_BACKEND must be background or redis")
        if self.workflow_max_cost is not None and (
            self.workflow_input_cost_per_million is None or self.workflow_output_cost_per_million is None
        ):
            raise ValueError("cost budget requires both configured token prices")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
