import asyncio
import json

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from app.agents.runner import run_agent
from app.agents.state import FinalAnswer
from app.config.settings import Settings
from app.evaluation.agent_fixtures import ScriptedToolProvider, seed_agent
from app.evaluation.fixtures import isolated_db
from app.llm.json_output import unwrap_json_fence


VALID = '{"answer":"中文回答","citations":[],"insufficient_evidence":true}'


@pytest.mark.parametrize('content,unwrapped', [
    (VALID, False), (' \n' + VALID + '\n ', False),
    ('```json\n' + VALID + '\n```', True),
    (' \n```JSON  \r\n' + VALID + '\r\n```\n ', True),
    ('```\n' + VALID + '\n```', True),
])
def test_complete_outer_json_fence_preserves_strict_answer(content, unwrapped):
    normalized, changed = unwrap_json_fence(content)
    assert changed is unwrapped
    assert FinalAnswer.model_validate_json(normalized).answer == '中文回答'


@pytest.mark.parametrize('content', [
    '这是回答：\n```json\n' + VALID + '\n```',
    '```json\n' + VALID + '\n```\n补充说明',
    '```python\n' + VALID + '\n```',
    '```json\n' + VALID,
    '```json\n' + VALID + '\n```\n```json\n' + VALID + '\n```',
    '```json\n{"answer":"缺少字段"}\n```',
    '```json\n{"answer":"回答","citations":[],"insufficient_evidence":"true"}\n```',
    '```json\n{"answer":"回答",}\n```',
])
def test_fence_handling_does_not_repair_invalid_json_or_schema(content):
    with pytest.raises(ValidationError):
        FinalAnswer.model_validate_json(unwrap_json_fence(content)[0])


@pytest.mark.parametrize('bad_citation', [False, True])
def test_runner_accepts_wrapped_json_and_still_checks_evidence(tmp_path, bad_citation):
    class FencedProvider(ScriptedToolProvider):
        async def complete_tools(self, *args, **kwargs):
            result = await super().complete_tools(*args, **kwargs)
            message = result['message']
            if not message.get('tool_calls'):
                message['content'] = '```json\n' + message['content'] + '\n```'
            return result

    async def scenario():
        log_path = tmp_path / 'agent.jsonl'
        settings = Settings(_env_file=None, agent_enabled=True, deepseek_api_key='', agent_log_path=str(log_path))
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            provider = FencedProvider([{'tool':'get_memory'}], final_fault='citation' if bad_citation else None)
            result = await run_agent(db, own.user.id, '读取学习记忆', [], provider, settings,
                                     checkpointer=InMemorySaver())
        assert result['state']['termination_reason'] == ('grounding_failure' if bad_citation else 'completed')
        rows = [json.loads(line) for line in log_path.read_text().splitlines()]
        event = next(r for r in rows if r['message'] == 'agent_response_normalized')
        assert event['normalization'] == 'json_code_fence'
        assert event['response_chars'] > event['normalized_response_chars']
        assert not any(r['message'] == 'agent_response_validation_failed' for r in rows)
    asyncio.run(scenario())
