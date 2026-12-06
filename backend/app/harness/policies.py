"""Pure budget/retry policies shared by injected runtimes."""
import json
from app.harness.exceptions import Stopped


class BudgetPolicy:
    def __init__(self, config):
        self.config = config

    def reserve_model(self, meter, messages, schemas):
        cfg = self.config
        reserve = len(json.dumps([messages, schemas], ensure_ascii=False).encode()) + 256 + cfg.agent_output_tokens
        if (meter.get('llm_requests', 0) >= cfg.agent_max_llm_requests
                or meter.get('tokens_reserved', 0) + reserve > cfg.agent_max_tokens):
            raise Stopped('budget_exceeded')
        return dict(llm_requests=meter.get('llm_requests',0)+1,
                    tokens_reserved=meter.get('tokens_reserved',0)+reserve,total_tokens=None)

    def check_actual_usage(self, meter):
        if meter.get('input_tokens',0)+meter.get('output_tokens',0) > self.config.agent_max_tokens:
            raise Stopped('budget_exceeded')

    def reserve_tool(self, meter):
        if meter.get('tool_calls',0) >= self.config.agent_max_tool_calls:
            raise Stopped('budget_exceeded')
        return dict(tool_calls=meter.get('tool_calls',0)+1)


def should_retry(error_type, attempt, max_retries, retryable):
    return error_type in retryable and attempt < max_retries
