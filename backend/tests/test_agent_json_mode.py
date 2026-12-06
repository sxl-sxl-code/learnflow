import asyncio
import copy
import json
from unittest.mock import patch

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from app.agents.runner import run_agent
from app.agents.tools import Dispatcher, ToolContext, ToolError, tool_schemas
from app.config.settings import Settings
from app.evaluation.agent_fixtures import ScriptedToolProvider, seed_agent
from app.evaluation.fixtures import isolated_db
from app.llm.provider import DeepSeekProvider, LLMError
from app.models import Memory


@pytest.mark.parametrize('enabled', [True, False])
@pytest.mark.parametrize('tool_response', [True, False])
def test_json_mode_preserves_native_tools_and_caller_messages(enabled, tool_response):
    messages = [{'role': 'system', 'content': 'Existing system rules'}, {'role':'user', 'content':'读取记忆'}]
    original = copy.deepcopy(messages)
    reply = {'role':'assistant', 'content':None, 'tool_calls':[
        {'id':'one','type':'function','function':{'name':'get_memory','arguments':'{}'}}]} if tool_response else {
        'role':'assistant','content':'{"answer":"没有记录","citations":[],"insufficient_evidence":true}'}
    def handler(request):
        payload = json.loads(request.content)
        assert payload['tool_choice'] == 'auto' and payload['tools']
        assert (payload.get('response_format') == {'type':'json_object'}) is enabled
        if enabled:
            assert 'JSON' in payload['messages'][0]['content']
        return httpx.Response(200, json={'choices':[{'finish_reason':'tool_calls' if tool_response else 'stop','message':reply}],
                                         'usage':{'prompt_tokens':10,'completion_tokens':5}})
    async def scenario():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch('app.llm.provider.httpx.AsyncClient', return_value=client):
            result = await DeepSeekProvider(Settings(_env_file=None, deepseek_api_key='fixture',
                agent_json_mode=enabled)).complete_tools(messages, tool_schemas(), max_tokens=256)
        assert bool(result['message']['tool_calls']) is tool_response
        assert messages == original
    asyncio.run(scenario())


@pytest.mark.parametrize('content', ['', '   \n ', None])
def test_json_mode_blank_final_response_is_a_diagnosed_failure(content):
    async def scenario():
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda _:httpx.Response(200,json={
            'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':content}}]})))
        with patch('app.llm.provider.httpx.AsyncClient', return_value=client):
            with pytest.raises(LLMError) as error:
                await DeepSeekProvider(Settings(_env_file=None,deepseek_api_key='fixture')).complete_tools([],[],max_tokens=256)
        assert error.value.diagnostics['response_stage'] == 'final_content'
        assert error.value.diagnostics['validation_error_types'] == ['empty_content']
    asyncio.run(scenario())


def test_existing_owned_id_cannot_be_cited_without_a_tool_observation():
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            memory = db.scalar(select(Memory).where(Memory.user_id==own.user.id))
            class Provider(ScriptedToolProvider):
                async def complete_tools(self, *args, **kwargs):
                    result = await super().complete_tools(*args, **kwargs)
                    if not result['message'].get('tool_calls'):
                        final = json.loads(result['message']['content'])
                        final['citations'] = ['memory:'+memory.id]
                        result['message']['content'] = json.dumps(final)
                    return result
            result = await run_agent(db,own.user.id,'读取掌握度',[],Provider([{'tool':'get_mastery'}]),
                Settings(_env_file=None,agent_enabled=True,deepseek_api_key='',agent_log_path=None),
                checkpointer=InMemorySaver())
            assert result['state']['termination_reason']=='grounding_failure'
            assert result['state']['final'] is None
    asyncio.run(scenario())


def test_observed_evidence_is_rechecked_in_the_database_before_accepting_answer():
    async def scenario():
        with isolated_db() as db:
            own, _ = await seed_agent(db)
            class Provider(ScriptedToolProvider):
                async def complete_tools(self, *args, **kwargs):
                    result = await super().complete_tools(*args, **kwargs)
                    if not result['message'].get('tool_calls'):
                        for row in db.scalars(select(Memory).where(Memory.user_id==own.user.id)):
                            db.delete(row)
                        db.commit()
                    return result
            result = await run_agent(db,own.user.id,'读取记忆',[],Provider([{'tool':'get_memory'}]),
                Settings(_env_file=None,agent_enabled=True,deepseek_api_key='',agent_log_path=None),
                checkpointer=InMemorySaver())
            assert result['state']['termination_reason']=='authorization_failure'
            assert result['state']['final'] is None
    asyncio.run(scenario())


def test_reference_verification_rejects_foreign_owned_records_and_out_of_scope_chunks():
    async def scenario():
        with isolated_db() as db:
            own, other = await seed_agent(db)
            dispatcher = Dispatcher(db,ToolContext(own.user.id,(own.resource.id,)))
            foreign = db.scalar(select(Memory).where(Memory.user_id==other.user.id))
            with pytest.raises(ToolError):
                dispatcher.verify_reference('memory:'+foreign.id)
            with pytest.raises(ToolError):
                dispatcher.verify_reference('unit:'+other.units[0].id)
            dispatcher.verify_reference('unit:'+own.units[0].id)
    asyncio.run(scenario())
