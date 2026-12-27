from dataclasses import dataclass


@dataclass(frozen=True)
class HarnessConfig:
    """Defaults mirror the existing runtime; usable without application Settings."""
    agent_max_llm_requests: int = 16
    agent_max_tool_calls: int = 20
    agent_max_tokens: int = 256000
    agent_output_tokens: int = 2048
    agent_max_retries: int = 1
    agent_tool_timeout_seconds: float = 10
    agent_max_seconds: float = 180
    deepseek_model: str = 'mock'
    agent_log_path: str | None = None

    @property
    def llm_model(self):
        return self.deepseek_model
