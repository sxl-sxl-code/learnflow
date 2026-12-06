import ast
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from app.harness.config import HarnessConfig
from app.harness.exceptions import ToolError, Stopped
from app.harness.runtime import AgentRuntime, build_graph
from app.harness.state import MemoryRunStore
from app.harness.tools.executor import ToolExecutor
from app.harness.tools.registry import ToolRegistry, ToolSpec
from app.harness.tools.mcp.config import ServerConfig
from app.harness.tools.mcp.schema import validate_arguments
from app.harness.tools.mcp.client import MCPManager, provider_name

SERVER = Path(__file__).with_name('fixtures') / 'mcp_server.py'


def config(namespace='fixture', **kwargs):
    return ServerConfig(enabled=True, namespace=namespace, command=sys.executable,
        args=[str(SERVER)], owner_user_id='owner', allowed_tools=['search'], **kwargs)


def executor(registry, user='owner'):
    return ToolExecutor(registry, SimpleNamespace(user_id=user))


def test_harness_has_no_learning_or_sql_dependencies():
    for path in (Path(__file__).parents[1]/'app/harness').rglob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or '').startswith(('app.models', 'app.services', 'app.agents', 'sqlalchemy'))


def test_mcp_config_and_schema_fail_closed():
    with pytest.raises(ValueError):
        ServerConfig(enabled=True, namespace='github', command='server')
    with pytest.raises(ValueError):
        config(transport='streamable_http', url='http://example.com/mcp')
    with pytest.raises(ToolError):
        validate_arguments({'type': 'object'}, {'user_id': 'victim'})
    with pytest.raises(ToolError):
        validate_arguments({'type': 'object', 'properties': {'n': {'type': 'integer'}}}, {'n': True})
    assert len(provider_name('github', 'long' * 32)) == 64


def test_real_stdio_discovery_call_refresh_and_close():
    async def scenario():
        events=[]
        manager=MCPManager({'one':config(), 'two':config('second')}, lambda e,**kw: events.append((e,kw)))
        try:
            assert not (await manager.registry_for('stranger')).tools
            registry=await manager.registry_for('owner')
            assert set(registry.tools)=={'fixture__search','second__search'}
            ex=executor(registry)
            rows=await ex.execute('fixture__search', ex.validate('fixture__search','{"query":"agent"}'),call_id='c1')
            assert rows[0]['evidence_id'].startswith('mcp:one:')
            assert rows[0]['structured_content']['title']=='Fixture'
            ex.verify_reference(rows[0]['evidence_id'])
            with pytest.raises(ToolError):
                executor(registry, 'stranger').validate('fixture__search','{"query":"x"}')
            with pytest.raises(ToolError):
                ex.validate('fixture__write_item','{"query":"x"}')
            old=registry.fingerprint
            assert (await manager.registry_for('owner',refresh=True)).fingerprint==old
            assert manager.connections['one'].generation==1
            assert any(e=='MCP_CONNECTED' for e,_ in events)
        finally:
            await manager.close()
        assert all(c.task.done() for c in manager.connections.values())
    asyncio.run(scenario())


@pytest.mark.parametrize('mode,error',[('error','mcp_tool_error'),('binary','mcp_unsupported_content'),
                                        ('disconnect','mcp_protocol_error'),('slow','mcp_timeout')])
def test_protocol_failures_are_classified_and_reconnect_is_bounded(mode,error):
    async def scenario():
        manager=MCPManager({'one':config(timeout_seconds=2)})
        try:
            ex=executor(await manager.registry_for('owner'))
            args=ex.validate('fixture__search',json.dumps({'query':'x','mode':mode}))
            with pytest.raises((ToolError,TimeoutError)) as caught:
                await ex.execute('fixture__search',args)
            if isinstance(caught.value, ToolError):
                assert str(caught.value)==error
                assert 'private' not in str(caught.value)
            rows=await ex.execute('fixture__search',ex.validate('fixture__search','{"query":"recovered"}'))
            assert rows
            assert manager.connections['one'].generation<=2
        finally:
            await manager.close()
    asyncio.run(scenario())


def test_truncation_poisoning_schema_and_evidence_recovery():
    async def scenario():
        cfg=config(max_output_size=512).model_copy(update={'allowed_tools':['search','poison','bad_schema']})
        manager=MCPManager({'one':cfg})
        try:
            registry=await manager.registry_for('owner')
            assert set(registry.tools)=={'fixture__search'}
            assert manager.statuses['one']=='SCHEMA_INCOMPATIBLE'
            ex=executor(registry)
            rows=await ex.execute('fixture__search',ex.validate('fixture__search','{"query":"x","mode":"large"}'))
            assert rows[0]['truncated'] and len(rows[0]['content'].encode())<=512
            assert rows[0]['structured_content'] is None
            records=[{'tool':'fixture__search','status':'success','results':rows}]
            restored=executor(registry);restored.restore(records);restored.verify_reference(rows[0]['evidence_id'])
            with pytest.raises(ValueError): executor(registry,'stranger').restore(records)
            registry.tools['fixture__search']=replace(registry.tools['fixture__search'], version='changed')
            with pytest.raises(ValueError): executor(registry).restore(records)
        finally:
            await manager.close()
    asyncio.run(scenario())


class MixedModel:
    def __init__(self): self.calls=0
    async def complete_tools(self,messages,tools,**kwargs):
        self.calls+=1
        if self.calls==1:
            names=[t['function']['name'] for t in tools]
            return {'message':{'role':'assistant','tool_calls':[{'id':f'call-{i}','type':'function',
                'function':{'name':n,'arguments':'{"query":"memory"}'}} for i,n in enumerate(names)]},'usage':{}}
        observations=[json.loads(m['content']) for m in messages if m['role']=='tool']
        refs=[r['evidence_id'] for o in observations for r in o['results']]
        return {'message':{'role':'assistant','content':json.dumps({'answer':'Observed fixture evidence',
            'citations':refs,'insufficient_evidence':not refs})},'usage':{}}


async def mixed_demo():
    manager=MCPManager({'zotero-fixture':config('zotero'), 'github-fixture':config('github')})
    try:
        registry=await manager.registry_for('owner')
        runtime=AgentRuntime(MemoryRunStore(),executor(registry),MixedModel(),HarnessConfig())
        graph=build_graph(runtime,InMemorySaver())
        state=dict(run_id='demo',trace_id='demo',user_id='owner',task='Compare sources',
            messages=[{'role':'system','content':'Use tools; final JSON with answer, citations, insufficient_evidence.'},
                      {'role':'user','content':'Compare memory sources'}],pending_tool_calls=[],tool_results=[],evidence=[],
            step_count=0,tool_call_count=0,token_usage={},final=None)
        async with asyncio.timeout(10):
            result=await graph.ainvoke(state,{'configurable':{'thread_id':'demo'}})
        assert result['termination_reason']=='completed'
        assert len(result['evidence'])==2
        assert runtime.row.telemetry['usage_missing']
        return result
    finally:
        await manager.close()


def test_independent_runtime_with_real_mcp_and_mock_model():
    asyncio.run(mixed_demo())


def test_learnflow_legacy_and_harness_have_same_local_behavior():
    from app.agents.runner import run_agent
    from app.evaluation.agent_fixtures import ScriptedToolProvider, seed_agent
    from app.evaluation.fixtures import isolated_db
    from app.config.settings import Settings
    async def scenario():
        with isolated_db() as db:
            f,_=await seed_agent(db)
            results=[]
            for backend in ('legacy','harness'):
                cfg=Settings(_env_file=None,agent_enabled=True,agent_runtime_backend=backend,embedding_profile='hashing',agent_log_path=None)
                r=await run_agent(db,f.user.id,'Read memory',[],ScriptedToolProvider([{'tool':'get_memory'}]),cfg,checkpointer=InMemorySaver())
                results.append(r)
            assert results[0]['state']['final']==results[1]['state']['final']
            assert results[0]['state']['tool_results']==results[1]['state']['tool_results']
            assert results[0]['telemetry']['llm_requests']==results[1]['telemetry']['llm_requests']
    asyncio.run(scenario())


def test_real_streamable_http_transport():
    import socket
    import subprocess
    import httpx
    async def scenario():
        with socket.socket() as s:
            s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        process=subprocess.Popen([sys.executable,str(SERVER),'--http',str(port)],
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        cfg=config(transport='streamable_http',url=f'http://127.0.0.1:{port}/mcp')
        manager=MCPManager({'one':cfg})
        try:
            async with httpx.AsyncClient() as client:
                for _ in range(100):
                    try:
                        await client.get(cfg.url,timeout=.2)
                        break
                    except httpx.TransportError:
                        await asyncio.sleep(.05)
                else:
                    pytest.fail('HTTP fixture did not start')
            ex=executor(await manager.registry_for('owner'))
            rows=await ex.execute('fixture__search',ex.validate('fixture__search','{"query":"memory"}'))
            assert rows[0]['structured_content']['text'].endswith('memory')
        finally:
            await manager.close()
            process.terminate()
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill();process.wait(timeout=5)
    asyncio.run(scenario())


def test_mixed_learnflow_and_mcp_share_budget_and_evidence():
    from app.agents.runner import run_agent
    from app.config.settings import Settings
    from app.evaluation.fixtures import isolated_db
    from app.evaluation.agent_fixtures import seed_agent
    class Model(MixedModel):
        async def complete_tools(self,messages,tools,**kwargs):
            selected=[t for t in tools if t['function']['name'] in {'get_mastery','zotero__search','github__search'}]
            reply=await super().complete_tools(messages,selected,**kwargs)
            for call in reply['message'].get('tool_calls',[]):
                if call['function']['name']=='get_mastery': call['function']['arguments']='{}'
            return reply
    async def scenario():
        with isolated_db() as db:
            f,_=await seed_agent(db)
            configs={n:config(n).model_copy(update={'owner_user_id':f.user.id}) for n in ('zotero','github')}
            manager=MCPManager(configs)
            try:
                cfg=Settings(_env_file=None,agent_enabled=True,mcp_enabled=True,agent_log_path=None)
                r=await run_agent(db,f.user.id,'Compare sources and my mastery',[],Model(),cfg,
                    checkpointer=InMemorySaver(),mcp_manager=manager)
                assert r['status']=='completed'
                assert len(r['state']['evidence'])==3
                assert r['telemetry']['tool_calls']==3
                assert any(ref.startswith('mastery:') for ref in r['state']['final']['citations'])
                assert sum(ref.startswith('mcp:') for ref in r['state']['final']['citations'])==2
                limited=cfg.model_copy(update={'agent_max_tool_calls':1})
                r=await run_agent(db,f.user.id,'Compare sources',[],Model(),limited,
                    checkpointer=InMemorySaver(),mcp_manager=manager)
                assert r['state']['termination_reason']=='budget_exceeded'
                assert r['telemetry']['tool_calls']==1
            finally:
                await manager.close()
    asyncio.run(scenario())


def test_discovery_failure_keeps_local_tools_usable():
    from app.agents.runner import run_agent
    from app.config.settings import Settings
    from app.evaluation.fixtures import isolated_db
    from app.evaluation.agent_fixtures import seed_agent, ScriptedToolProvider
    async def scenario():
        with isolated_db() as db:
            f,_=await seed_agent(db)
            cfg=config().model_copy(update={'command':'/nonexistent/learnflow-mcp', 'owner_user_id':f.user.id})
            events=[]
            manager=MCPManager({'broken':cfg},lambda e,**kw:events.append(e))
            try:
                result=await run_agent(db,f.user.id,'Read memory',[],ScriptedToolProvider([{'tool':'get_memory'}]),
                    Settings(_env_file=None,agent_enabled=True,mcp_enabled=True,agent_log_path=None),
                    checkpointer=InMemorySaver(),mcp_manager=manager)
                assert result['status']=='completed'
                assert manager.statuses['broken']=='UNREACHABLE'
                assert events.count('RETRY_TRIGGERED')==1
            finally: await manager.close()
    asyncio.run(scenario())


def test_configured_text_errors_and_empty_results_never_become_evidence():
    async def scenario():
        cfg=config(error_text_prefixes=['Error:'],empty_text_prefixes=['No items found matching query:'])
        manager=MCPManager({'one':cfg})
        try:
            ex=executor(await manager.registry_for('owner'))
            with pytest.raises(ToolError,match='mcp_business_error'):
                await ex.execute('fixture__search',ex.validate('fixture__search','{"query":"x","mode":"text_error"}'))
            rows=await ex.execute('fixture__search',ex.validate('fixture__search','{"query":"x","mode":"empty"}'))
            assert rows==[] and ex.external_evidence=={}
        finally:await manager.close()
    asyncio.run(scenario())
