"""Budgeted JSON calls with the same usage/logging semantics as Agent and Judge."""
from app.llm.provider import DeepSeekProvider, LLMError
from app.observability.agent_log import ExecutionLog
from app.observability.llm_usage import ObserveLLMCall, accumulate_usage, usage_summary


class MeteredJsonProvider:
    def __init__(self, settings, *, role, max_requests):
        self.provider = DeepSeekProvider(settings)
        self.max_requests = max_requests
        self.meter = {'llm_requests': 0}
        self.log = ExecutionLog(settings, role=role, model=settings.deepseek_model)

    @property
    def calls(self):
        return self.meter['llm_requests']

    @property
    def telemetry(self):
        return usage_summary(self.meter)

    def finish(self, event, usage):
        self.meter.update(accumulate_usage(self.meter, usage))
        self.meter['llm_duration_ms'] = self.meter.get('llm_duration_ms', 0) + event['duration_ms']
        self.log.emit('llm_call_finished', **event, llm_requests=self.calls)

    async def complete_json(self, system, prompt):
        if self.max_requests is not None and self.calls >= self.max_requests:
            raise LLMError('JSON model request budget exhausted', 'budget_exceeded')
        self.meter['llm_requests'] += 1
        with ObserveLLMCall(self.finish, request_index=self.calls):
            return await self.provider.complete_json(system, prompt)
