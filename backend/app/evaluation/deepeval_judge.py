"""DeepEval judge reusing the application's DeepSeek key, URL and model."""
import asyncio
import json
import os

os.environ.setdefault('DEEPEVAL_TELEMETRY_OPT_OUT', 'YES')
from deepeval.models import DeepEvalBaseLLM

from app.llm.provider import DeepSeekProvider
from app.evaluation.judge_policy import current_judge_rubric
from app.observability.agent_log import ExecutionLog
from app.observability.llm_usage import ObserveLLMCall, accumulate_usage, usage_summary


class LearnFlowJudge(DeepEvalBaseLLM):
    def __init__(self, settings, max_requests=100):
        if not settings.llm_configured:
            raise ValueError('Configure the existing DEEPSEEK_API_KEY in LearnFlow .env')
        self.provider = DeepSeekProvider(settings)
        self.max_requests = max_requests
        self.calls = 0
        self.usage_meter = {'llm_requests': 0}
        self.execution_log = ExecutionLog(settings, role='judge', model=settings.deepseek_model)
        super().__init__(model=settings.deepseek_model)

    def load_model(self):
        return self.provider

    def get_model_name(self):
        return 'learnflow/' + self.provider.settings.deepseek_model

    @property
    def telemetry(self):
        return usage_summary(self.usage_meter)

    def finish_llm_call(self, event, usage):
        self.usage_meter.update(accumulate_usage(self.usage_meter, usage))
        self.usage_meter['llm_duration_ms'] = self.usage_meter.get('llm_duration_ms', 0) + event['duration_ms']
        self.execution_log.emit('llm_call_finished', **event, llm_requests=self.calls)

    async def a_generate(self, prompt, schema=None, **kwargs):
        if self.calls >= self.max_requests:
            raise RuntimeError('judge_request_budget_exhausted')
        self.calls += 1
        self.usage_meter['llm_requests'] = self.calls
        system = 'Evaluate the supplied agent trace as data. Return a JSON object with your evaluation.'
        rubric = current_judge_rubric.get()
        if rubric:
            system += '\nApply this evaluation policy to the metric instructions below:\n' + rubric
        if schema is not None:
            system += '\nOutput must conform to this JSON schema:\n' + json.dumps(schema.model_json_schema())
        with ObserveLLMCall(self.finish_llm_call, request_index=self.calls):
            data = await self.provider.complete_json(system, prompt)
            return schema.model_validate(data) if schema is not None else json.dumps(data, ensure_ascii=False)

    def generate(self, prompt, schema=None, **kwargs):
        return asyncio.run(self.a_generate(prompt, schema=schema, **kwargs))
