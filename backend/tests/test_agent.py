import asyncio
import json
from datetime import datetime, timedelta
from functools import partial
from unittest.mock import patch

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError
from sqlalchemy import func, select

from app.agents.runner import owned_run, run_agent
from app.agents.tools import Dispatcher, ProfileArguments, SearchArguments, ToolContext, ToolError, tool_schemas
from app.config.settings import Settings
from app.evaluation.agent import score, summarize
from app.evaluation.agent_fixtures import FaultDispatcher, ScriptedToolProvider, seed_agent
from app.evaluation.fixtures import isolated_db
from app.llm.provider import DeepSeekProvider, LLMError
from app.models import AgentRun, Mastery, Memory, ReviewTask


def cfg(**kw):
    return Settings(_env_file=None, deepseek_api_key='', agent_enabled=True, rate_limit_enabled=False, **kw)


def run(coro): return asyncio.run(coro)


def test_registry_has_strict_json_schema():
    schemas=tool_schemas()
    assert {s['function']['name'] for s in schemas} == {'search_knowledge','get_concept','get_mastery','get_memory','get_review_tasks'}
    assert all(s['function']['parameters']['additionalProperties'] is False for s in schemas)
    for args in ({'limit':True},{'limit':'1'},{'limit':0},{'user_id':'victim'},{'concept_id':''}):
        with pytest.raises(ValidationError): ProfileArguments.model_validate(args)
    with pytest.raises(ValidationError): SearchArguments(resource_id='r',query=' ',top_k=1)


@pytest.mark.parametrize('tool,field', [('search_knowledge','resource_id'),('get_concept','concept_id'),('get_mastery','concept_id'),('get_memory','concept_id'),('get_review_tasks','concept_id')])
def test_resource_authorization_at_dispatch(tool,field):
    async def scenario():
        with isolated_db() as db:
            f,other=await seed_agent(db)
            d=Dispatcher(db,ToolContext(f.user.id,(f.resource.id,)))
            args={field:other.resource.id if field=='resource_id' else other.concept.id}
            if field=='resource_id': args['query']='await'
            with pytest.raises(ToolError,match='authorization_failure'):
                await d.execute(tool,d.validate(tool,json.dumps(args)))
            with pytest.raises(ToolError): d.validate(tool,json.dumps({'user_id':other.user.id}))
    run(scenario())


def test_read_loop_observes_results_and_has_no_writes():
    async def scenario():
        with isolated_db() as db:
            f,_=await seed_agent(db);saver=InMemorySaver()
            p=ScriptedToolProvider([{'tool':'get_mastery'},{'tool':'get_memory'}])
            before=[db.scalar(select(func.count(t.id))) for t in (Mastery,Memory,ReviewTask)]
            result=await run_agent(db,f.user.id,'How am I doing?', [f.resource.id],p,cfg(),request_id='one',checkpointer=saver)
            assert result['status']=='completed'
            assert '0.25' in result['state']['final']['answer']
            assert len(result['state']['tool_results'])==2
            assert len(result['state']['evidence'])==2
            assert [db.scalar(select(func.count(t.id))) for t in (Mastery,Memory,ReviewTask)]==before
            calls=p.calls
            again=await run_agent(db,f.user.id,'How am I doing?', [f.resource.id],p,cfg(),request_id='one',checkpointer=saver)
            assert again['run_id']==result['run_id'] and p.calls==calls
            assert db.scalar(select(func.count(AgentRun.id)))==1
            with pytest.raises(ValueError,match='conflict'):
                await run_agent(db,f.user.id,'Different task', [f.resource.id],p,cfg(),request_id='one',checkpointer=saver)
    run(scenario())


@pytest.mark.parametrize('fault',['timeout','rate_limit','http_5xx'])
def test_model_transient_retry(fault):
    async def scenario():
        with isolated_db() as db:
            f,_=await seed_agent(db); p=ScriptedToolProvider([{'tool':'get_memory'}],fault=fault)
            r=await run_agent(db,f.user.id,'Read memory',[],p,cfg(),checkpointer=InMemorySaver())
            assert r['state']['termination_reason']=='completed'
            assert r['telemetry']['retry_count']==1 and p.calls==3
            assert any(e.get('error_category')==fault for e in r['telemetry']['events'])
    run(scenario())


@pytest.mark.parametrize('overrides',[{'agent_max_tokens':0},{'agent_max_llm_requests':0},{'agent_max_tool_calls':0}])
def test_budget_enforcement(overrides):
    async def scenario():
        with isolated_db() as db:
            f,_=await seed_agent(db); p=ScriptedToolProvider([{'tool':'get_memory'}])
            r=await run_agent(db,f.user.id,'Read memory',[],p,cfg(**overrides),checkpointer=InMemorySaver())
            assert r['state']['termination_reason']=='budget_exceeded'
            assert not r['state'].get('tool_results')
    run(scenario())


@pytest.mark.parametrize('fault',['tool_error','tool_timeout','tool_timeout_once','empty'])
def test_tool_failures_are_observed_without_fabrication(fault):
    async def scenario():
        with isolated_db() as db:
            f,_=await seed_agent(db)
            r=await run_agent(db,f.user.id,'Read mastery',[],ScriptedToolProvider([{'tool':'get_mastery'}]),
                cfg(agent_tool_timeout_seconds=.01),checkpointer=InMemorySaver(),dispatcher_factory=partial(FaultDispatcher,fault=fault))
            record=r['state']['tool_results'][0]
            if fault=='tool_timeout_once':
                assert record['status']=='success' and record['retry_count']==1
            else:
                assert not record['results']
                assert r['state']['final']['insufficient_evidence']
    run(scenario())


def test_checkpoint_recovery_skips_completed_model_node():
    async def scenario():
        with isolated_db() as db:
            f,_=await seed_agent(db);p=ScriptedToolProvider([{'tool':'get_memory'}]);saver=InMemorySaver()
            def crash(node,phase): raise RuntimeError('injected interrupt')
            with pytest.raises(RuntimeError):
                await run_agent(db,f.user.id,'Read memory',[],p,cfg(),request_id='recover',checkpointer=saver,fault_hook=crash)
            assert p.calls==1
            r=await run_agent(db,f.user.id,'Read memory',[],p,cfg(),request_id='recover',checkpointer=saver)
            assert p.calls==2 and r['state']['termination_reason']=='completed'
            assert r['telemetry']['llm_requests']==2
    run(scenario())


def test_multi_turn_parent_is_owned_and_scope_bound():
    async def scenario():
        with isolated_db() as db:
            f,other=await seed_agent(db);saver=InMemorySaver()
            first=await run_agent(db,f.user.id,'Read memory',[f.resource.id],ScriptedToolProvider([{'tool':'get_memory'}]),cfg(),checkpointer=saver)
            second=await run_agent(db,f.user.id,'What was the score?',[f.resource.id],ScriptedToolProvider([{'tool':'get_mastery'}]),cfg(),parent_run_id=first['run_id'],checkpointer=saver)
            assert second['state']['messages'][1:len(first['state']['messages'])]==first['state']['messages'][1:]
            with pytest.raises(LookupError):
                await run_agent(db,other.user.id,'Read prior',[],ScriptedToolProvider(),cfg(),parent_run_id=first['run_id'],checkpointer=saver)
            with pytest.raises(ValueError,match='scope'):
                await run_agent(db,f.user.id,'Read prior',[],ScriptedToolProvider(),cfg(),parent_run_id=first['run_id'],checkpointer=saver)
    run(scenario())


@pytest.mark.parametrize('fault',['citation','missing'])
def test_final_grounding_rejects_invented_or_missing_citations(fault):
    async def scenario():
        with isolated_db() as db:
            f,_=await seed_agent(db)
            r=await run_agent(db,f.user.id,'Read memory',[],ScriptedToolProvider([{'tool':'get_memory'}],final_fault=fault),cfg(),checkpointer=InMemorySaver())
            assert r['state']['termination_reason']=='grounding_failure' and not r['state']['final']
    run(scenario())


@pytest.mark.parametrize('status,error',[(429,'rate_limit'),(503,'http_5xx'),(401,'http_error'),(402,'payment_required')])
def test_native_provider_maps_http_failures(status,error):
    async def scenario():
        def handler(req):
            payload=json.loads(req.content)
            assert payload['tool_choice']=='auto' and payload['tools']
            assert payload['thinking']['type']=='disabled'
            return httpx.Response(status,json={'error':'private provider text must not escape'})
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch('app.llm.provider.httpx.AsyncClient',return_value=client):
            with pytest.raises(LLMError) as exc:
                await DeepSeekProvider(Settings(_env_file=None,deepseek_api_key='test-secret')).complete_tools([],tool_schemas(),max_tokens=64)
            assert exc.value.error_type==error and 'private' not in str(exc.value)
    run(scenario())


@pytest.mark.parametrize('data',[{}, {'choices':[]}, {'choices':[{'finish_reason':'length','message':{'content':'partial'}}]}, {'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':42}}]}])
def test_native_provider_rejects_invalid_response(data):
    async def scenario():
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(200,json=data)))
        with patch('app.llm.provider.httpx.AsyncClient',return_value=client):
            with pytest.raises(LLMError,match='response'):
                await DeepSeekProvider(Settings(_env_file=None,deepseek_api_key='test')).complete_tools([],tool_schemas(),max_tokens=64)
    run(scenario())


def test_no_live_fallback():
    async def scenario():
        with pytest.raises(LLMError,match='configured'):
            await DeepSeekProvider(cfg()).complete_tools([],tool_schemas(),max_tokens=64)
    run(scenario())


def test_trace_omits_raw_user_content():
    async def scenario():
        with isolated_db() as db:
            f,_=await seed_agent(db)
            r=await run_agent(db,f.user.id,'private-secret-prompt',[],ScriptedToolProvider([{'tool':'get_memory'}]),cfg(),checkpointer=InMemorySaver())
            text=json.dumps(r['telemetry'])
            assert 'private-secret-prompt' not in text and 'blocking I/O' not in text
    run(scenario())


def test_provider_accepts_null_optional_tool_calls():
    async def scenario():
        data={'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':'{}','tool_calls':None}}],
              'usage':{'prompt_tokens':10,'completion_tokens':2}}
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(200,json=data)))
        with patch('app.llm.provider.httpx.AsyncClient',return_value=client):
            r=await DeepSeekProvider(Settings(_env_file=None,deepseek_api_key='test')).complete_tools([],tool_schemas(),max_tokens=64)
            assert r['message']['tool_calls']==[] and r['usage']['input_tokens']==10
    run(scenario())


def test_scoring_separates_valid_arguments_execution_and_result_use():
    case={'expected_tool':['get_mastery'],'expected_arguments':[{'limit':1}], 'expected_evidence':[],
          'expected_behavior':{'termination':'completed','answer_contains':['0.25']},'expected_failure_condition':None}
    result={'state':{'tool_results':[{'tool':'get_mastery','arguments':{'limit':2},'validation_status':'valid','status':'success'}],
                    'final':{'answer':'Everything is perfect','citations':[]},'termination_reason':'completed'},'telemetry':{}}
    scores=score(case,result)
    assert scores['tool_selection_correct'] and scores['argument_correct']==0
    assert scores['execution_success']==1 and not scores['result_use_correct']
    assert not scores['automated_contract_success'] and scores['task_success'] is None


def test_recovery_metric_does_not_count_expected_stop_as_recovered():
    scores={'tool_selection_correct':False,'argument_correct':0,'argument_n':1,'execution_success':0,'execution_n':0,
            'automated_contract_success':True,'result_use_correct':None,'task_success':None,'multi_turn_state_consistency':None,
            'citation_valid':0,'citation_n':0,'human_grounding_support':None,'failure_categories':['timeout']}
    rows=[dict(strategy='agent',execution_status='RUN',latency_ms=1,scores=scores,recovery_opportunity=True,
               termination_reason='timeout',telemetry={},duplicate_side_effect_count=0)]
    summary=summarize(rows,'offline',(None,None))['agent']
    assert summary['failure_recovery_rate']['value']==0
    assert summary['task_success_rate']['denominator']==0
    assert summary['input_tokens'] is None


def test_human_annotations_require_owned_run_link_and_reviewer():
    import importlib.util
    from pathlib import Path
    spec=importlib.util.spec_from_file_location('score_agent_annotations',Path(__file__).resolve().parents[2]/'scripts/score_agent_annotations.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    rows=[{'case_id':'c','run_id':'r','scores':{}}]
    with pytest.raises(ValueError): module.apply_annotations(rows,[{'case_id':'c','run_id':'r','task_success':True}])
    with pytest.raises(ValueError): module.apply_annotations(rows,[{'case_id':'c','run_id':'unknown','task_success':None}])
    module.apply_annotations(rows,[{'case_id':'c','run_id':'r','reviewer':'human reviewer','task_success':False}])
    assert rows[0]['scores']['task_success'] is False


def test_provider_normalizes_deepseek_nonstream_tool_index():
    async def scenario():
        data={'choices':[{'finish_reason':'tool_calls','message':{'role':'assistant','content':None,
              'tool_calls':[{'index':0,'id':'native-id','type':'function','function':{'name':'get_mastery','arguments':'{}'}}]}}],
              'usage':{'prompt_tokens':30,'completion_tokens':10}}
        client=httpx.AsyncClient(transport=httpx.MockTransport(lambda req:httpx.Response(200,json=data)))
        with patch('app.llm.provider.httpx.AsyncClient',return_value=client):
            r=await DeepSeekProvider(Settings(_env_file=None,deepseek_api_key='test')).complete_tools([],tool_schemas(),max_tokens=64)
            assert r['message']['tool_calls'][0]['function']['name']=='get_mastery'
            assert 'index' not in r['message']['tool_calls'][0]
    run(scenario())


def test_agent_api_auth_scope_idempotency_and_parent_ownership():
    async def scenario():
        from fastapi import FastAPI
        from app.agents.api import router
        from app.db.session import get_db
        from app.security.auth import create_access_token
        app=FastAPI();app.include_router(router,prefix='/api/v1')
        with isolated_db() as db:
            f,other=await seed_agent(db)
            f.user.email='agent-user@example.test';other.user.email='agent-other@example.test';db.commit()
            token,_=create_access_token(f.user);other_token,_=create_access_token(other.user)
            async def test_db():
                yield db
            app.dependency_overrides[get_db]=test_db
            provider=ScriptedToolProvider([{'tool':'get_mastery'}])
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://testserver') as client:
                payload={'task':'Read my score','resource_ids':[f.resource.id]}
                response=await client.post('/api/v1/agent/runs',json=payload)
                assert response.status_code==401
                headers={'Authorization':'Bearer '+token,'Idempotency-Key':'api-idempotent'}
                with patch('app.agents.api.get_settings',return_value=cfg()), patch('app.agents.api.DeepSeekProvider',return_value=provider):
                    response=await client.post('/api/v1/agent/runs',json=payload,headers=headers)
                    assert response.status_code==200,response.text
                    body=response.json();assert body['final']['citations']
                    assert 'messages' not in body and 'task' not in json.dumps(body['telemetry'])
                    again=await client.post('/api/v1/agent/runs',json=payload,headers=headers)
                    assert again.json()['run_id']==body['run_id'] and provider.calls==2
                    foreign=await client.get('/api/v1/agent/runs/'+body['run_id'],headers={'Authorization':'Bearer '+other_token})
                    assert foreign.status_code==404
                    denied=await client.post('/api/v1/agent/runs',json={'task':'Search','resource_ids':[other.resource.id]},headers=headers)
                    assert denied.status_code==404
                    spoof=await client.post('/api/v1/agent/runs',json={**payload,'user_id':other.user.id},headers=headers)
                    assert spoof.status_code==422
                    disabled=cfg().model_copy(update={'agent_enabled':False})
                    with patch('app.agents.api.get_settings',return_value=disabled):
                        response=await client.post('/api/v1/agent/runs',json=payload,headers=headers)
                        assert response.status_code==503
    run(scenario())


def test_budget_update_does_not_schedule_unguarded_autoflush():
    from app.agents.runner import Execution, Stopped
    from sqlalchemy import update, inspect
    async def scenario():
        with isolated_db() as db:
            f,_=await seed_agent(db)
            row=AgentRun(user_id=f.user.id,request_id='key',fingerprint='hash',lease_token='owned',
                         expires_at=datetime.utcnow()+timedelta(hours=1),telemetry={})
            db.add(row);db.commit()
            execution=Execution(db,row,Dispatcher(db,ToolContext(f.user.id,())),ScriptedToolProvider(),cfg(),'owned')
            execution.save(llm_requests=1,status='running')
            assert not inspect(row).attrs.telemetry.history.has_changes()
            assert not inspect(row).attrs.status.history.has_changes()
            db.execute(update(AgentRun).where(AgentRun.id==row.id).values(lease_token='new-owner').execution_options(synchronize_session=False));db.commit()
            with pytest.raises(Stopped,match='lease_lost'): execution.save(llm_requests=999)
            db.refresh(row)
            assert row.telemetry['llm_requests']==1
    run(scenario())


def test_runtime_timeout_and_model_usage_are_recorded():
    async def scenario():
        class Slow:
            async def complete_tools(self,*args,**kw): await asyncio.sleep(1)
        with isolated_db() as db:
            f,_=await seed_agent(db)
            result=await run_agent(db,f.user.id,'Read memory',[],Slow(),cfg(agent_max_seconds=.01),checkpointer=InMemorySaver())
            assert result['state']['termination_reason']=='timeout'
            assert result['telemetry']['usage_missing']
    run(scenario())


def test_provider_omits_empty_historical_tool_calls():
    async def scenario():
        def handler(req):
            messages=json.loads(req.content)['messages']
            assert 'tool_calls' not in messages[0]
            return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'role':'assistant','content':'{}'}}]})
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch('app.llm.provider.httpx.AsyncClient',return_value=client):
            await DeepSeekProvider(Settings(_env_file=None,deepseek_api_key='test')).complete_tools(
                [{'role':'assistant','content':'prior answer','tool_calls':[]},{'role':'user','content':'follow up'}],tool_schemas(),max_tokens=64)
    run(scenario())
